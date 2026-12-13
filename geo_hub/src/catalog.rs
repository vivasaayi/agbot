//! Product catalog registry (Track A batch 2).
//!
//! The catalog is the authoritative cross-source product graph. Producers hand
//! the catalog a [`ProductRecordDraft`] (from `shared::product_graph`); this
//! module derives the deterministic identity, validates the input graph, and
//! persists the node plus its input edges transactionally.
//!
//! Identity is `(kind, parameters_hash)` — deterministic over the algorithm,
//! parameters, and sorted inputs. Registration is therefore idempotent: the
//! same draft registered twice returns the same `product_id` and creates no
//! duplicate row. Scope (farm/field/season/scene, time, bbox) is descriptive
//! metadata, not identity.
//!
//! The provenance lineage write path is layered on top of `register_product`
//! in Track A batch 3; this batch establishes the catalog and its graph
//! invariants (mask-first ordering, unknown-input rejection, dedupe, filters).

use crate::db::DbPool;
use crate::provenance_store::{self, ProvenanceStoreError};
use provenance::{lineage_record_for_product_draft, ActorIdentity};
use shared::product_graph::{ProductLevel, ProductRecordDraft};
use sqlx::Row;
use std::path::{Path, PathBuf};
use std::str::FromStr;
use thiserror::Error;

/// Failure modes of catalog registration and lookup.
#[derive(Debug, Error)]
pub enum CatalogError {
    #[error("unknown catalog import farm: {0}")]
    UnknownFarm(String),
    #[error("input product {product_id} (role {role}) is not registered")]
    InputNotFound { product_id: String, role: String },
    #[error("quality mask {product_id} must be registered before the product that references it")]
    MaskNotRegistered { product_id: String },
    #[error("failed to serialize {what}: {source}")]
    Serialize {
        what: &'static str,
        source: serde_json::Error,
    },
    #[error("failed to deserialize {what}: {source}")]
    Deserialize {
        what: &'static str,
        source: serde_json::Error,
    },
    #[error("stored product {product_id} has an invalid level: {value}")]
    InvalidLevel { product_id: String, value: String },
    #[error("failed to persist provenance lineage: {0}")]
    Lineage(#[from] ProvenanceStoreError),
    #[error("failed to reclaim artifact file {path}: {source}")]
    Io {
        path: String,
        source: std::io::Error,
    },
    #[error(transparent)]
    Db(#[from] sqlx::Error),
}

/// A catalog product row as persisted.
#[derive(Debug, Clone, serde::Serialize)]
pub struct RegisteredProduct {
    pub product_id: String,
    pub level: ProductLevel,
    pub kind: String,
    pub algorithm_id: String,
    pub algorithm_version: String,
    pub parameters: serde_json::Value,
    pub parameters_hash: String,
    pub path: Option<String>,
    pub format: Option<String>,
    pub checksum_sha256: Option<String>,
    pub crs: Option<String>,
    /// `[min_x, min_y, max_x, max_y]` when the product is georeferenced.
    pub bbox: Option<[f64; 4]>,
    pub gsd_m_per_px: Option<f64>,
    pub temporal_start: Option<String>,
    pub temporal_end: Option<String>,
    pub farm_id: Option<String>,
    pub field_id: Option<String>,
    pub season_id: Option<String>,
    pub scene_id: Option<String>,
    pub source_id: Option<String>,
    pub quality_mask_product_id: Option<String>,
    pub confidence: Option<f64>,
    pub confidence_method: Option<String>,
    pub quality_summary: Option<serde_json::Value>,
    pub status: String,
    pub superseded_by: Option<String>,
    pub provenance_id: Option<String>,
    pub created_at: String,
}

/// A directed edge in the product graph: `product_id` consumes
/// `input_product_id` in the given `role` (e.g. `band:nir`, `mask`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ProductInputEdge {
    pub input_product_id: String,
    pub role: String,
}

/// Filter for [`list_products`]. All set fields are ANDed together. `bbox`
/// (`[min_x, min_y, max_x, max_y]`) selects products whose bbox intersects it.
#[derive(Debug, Default, Clone)]
pub struct ProductFilter {
    pub farm_id: Option<String>,
    pub field_id: Option<String>,
    pub season_id: Option<String>,
    pub scene_id: Option<String>,
    pub source_id: Option<String>,
    pub level: Option<ProductLevel>,
    pub kind: Option<String>,
    pub status: Option<String>,
    /// Lower bound: keep products whose `temporal_end >= temporal_start`.
    pub temporal_start: Option<String>,
    /// Upper bound: keep products whose `temporal_start <= temporal_end`.
    pub temporal_end: Option<String>,
    pub bbox: Option<[f64; 4]>,
}

/// Register a producer draft into the catalog and return its deterministic
/// `product_id`.
///
/// Enforces:
/// - **unknown-input rejection**: every declared input must already be
///   registered ([`CatalogError::InputNotFound`]);
/// - **mask-first ordering**: a referenced `quality_mask` must already be
///   registered ([`CatalogError::MaskNotRegistered`]);
/// - **dedupe**: identity is `(kind, parameters_hash)`; re-registering an
///   identical draft is a no-op that returns the existing id.
///
/// The product row, all its input edges (declared inputs plus the mask edge),
/// and its provenance lineage record are written in a single transaction, so a
/// registered product always has a traceable lineage.
///
/// This form attributes the lineage to a default catalog `SystemService`
/// actor; use [`register_product_with_actor`] to attribute a specific producer.
pub async fn register_product(
    pool: &DbPool,
    draft: &ProductRecordDraft,
    created_at: &str,
) -> Result<String, CatalogError> {
    register_product_with_actor(
        pool,
        draft,
        &ActorIdentity::system("geo_hub:catalog"),
        created_at,
    )
    .await
}

/// Register a product attributing its lineage to `actor`. See
/// [`register_product`] for the enforced invariants.
pub async fn register_product_with_actor(
    pool: &DbPool,
    draft: &ProductRecordDraft,
    actor: &ActorIdentity,
    created_at: &str,
) -> Result<String, CatalogError> {
    let mut tx = pool.begin().await?;
    let id = register_in_transaction(&mut tx, draft, actor, created_at).await?;
    tx.commit().await?;
    Ok(id)
}

pub(crate) async fn register_in_transaction(
    tx: &mut sqlx::Transaction<'_, crate::db::Backend>,
    draft: &ProductRecordDraft,
    actor: &ActorIdentity,
    created_at: &str,
) -> Result<String, CatalogError> {
    let product_id = draft.product_id();
    let parameters_hash = draft.parameters_hash();

    // Idempotent dedupe on identity.
    if let Some(row) = sqlx::query(
        "SELECT product_id FROM catalog_products WHERE kind = $1 AND parameters_hash = $2",
    )
    .bind(&draft.kind)
    .bind(&parameters_hash)
    .fetch_optional(&mut **tx)
    .await?
    {
        let existing: String = row.get("product_id");
        return Ok(existing);
    }

    // Mask-first ordering: the referenced mask must already exist.
    if let Some(mask) = &draft.quality_mask {
        if !product_exists(tx, &mask.product_id).await? {
            return Err(CatalogError::MaskNotRegistered {
                product_id: mask.product_id.clone(),
            });
        }
    }

    // Unknown-input rejection: every declared input must already exist.
    for input in &draft.inputs {
        if !product_exists(tx, &input.product_id).await? {
            return Err(CatalogError::InputNotFound {
                product_id: input.product_id.clone(),
                role: input.role.clone(),
            });
        }
    }

    let parameters_json =
        serde_json::to_string(&draft.parameters).map_err(|source| CatalogError::Serialize {
            what: "parameters",
            source,
        })?;
    let spatial_ref_json = match &draft.spatial_ref {
        Some(sr) => Some(
            serde_json::to_string(sr).map_err(|source| CatalogError::Serialize {
                what: "spatial_ref",
                source,
            })?,
        ),
        None => None,
    };
    let quality_summary_json = match &draft.quality_summary {
        Some(qs) => Some(
            serde_json::to_string(qs).map_err(|source| CatalogError::Serialize {
                what: "quality_summary",
                source,
            })?,
        ),
        None => None,
    };

    let (crs, bbox) = match &draft.spatial_ref {
        Some(sr) => (
            sr.crs.clone(),
            sr.bbox
                .as_ref()
                .map(|b| (b.min_lon, b.min_lat, b.max_lon, b.max_lat)),
        ),
        None => (None, None),
    };
    let (bbox_min_x, bbox_min_y, bbox_max_x, bbox_max_y) = match bbox {
        Some((a, b, c, d)) => (Some(a), Some(b), Some(c), Some(d)),
        None => (None, None, None, None),
    };

    let (path, format, checksum) = match &draft.artifact {
        Some(a) => (
            Some(a.path.clone()),
            Some(a.format.clone()),
            a.checksum_sha256.clone(),
        ),
        None => (None, None, None),
    };
    let quality_mask_product_id = draft.quality_mask.as_ref().map(|m| m.product_id.clone());

    sqlx::query(
        r#"
        INSERT INTO catalog_products (
            product_id, level, kind, algorithm_id, algorithm_version,
            parameters_json, parameters_hash, path, format, checksum_sha256,
            spatial_ref_json, crs, bbox_min_x, bbox_min_y, bbox_max_x, bbox_max_y,
            gsd_m_per_px, temporal_start, temporal_end, farm_id, field_id,
            season_id, scene_id, source_id, quality_mask_product_id, confidence,
            confidence_method, quality_summary_json, status, provenance_id, created_at
        ) VALUES (
            $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21,
            $22, $23, $24, $25, $26, $27, $28, 'registered', $29, $30
        )
        "#,
    )
    .bind(&product_id)
    .bind(draft.level.as_str())
    .bind(&draft.kind)
    .bind(&draft.algorithm_id)
    .bind(&draft.algorithm_version)
    .bind(&parameters_json)
    .bind(&parameters_hash)
    .bind(&path)
    .bind(&format)
    .bind(&checksum)
    .bind(&spatial_ref_json)
    .bind(&crs)
    .bind(bbox_min_x)
    .bind(bbox_min_y)
    .bind(bbox_max_x)
    .bind(bbox_max_y)
    .bind(draft.gsd_m_per_px)
    .bind(&draft.scope.temporal_start)
    .bind(&draft.scope.temporal_end)
    .bind(&draft.scope.farm_id)
    .bind(&draft.scope.field_id)
    .bind(&draft.scope.season_id)
    .bind(&draft.scope.scene_id)
    .bind(&draft.source_id)
    .bind(&quality_mask_product_id)
    .bind(draft.confidence)
    .bind(&draft.confidence_method)
    .bind(&quality_summary_json)
    .bind(&product_id) // provenance_id: the lineage artifact id equals the product id
    .bind(created_at)
    .execute(&mut **tx)
    .await?;

    // Input edges: declared inputs plus the quality-mask edge.
    for input in &draft.inputs {
        insert_edge(tx, &product_id, &input.product_id, &input.role).await?;
    }
    if let Some(mask) = &draft.quality_mask {
        insert_edge(tx, &product_id, &mask.product_id, &mask.role).await?;
    }

    // Provenance lineage, written in the same transaction as the domain row so a
    // registered product is never left without a traceable lineage.
    let lineage = lineage_record_for_product_draft(draft, actor.clone(), created_at);
    provenance_store::append_lineage(&mut **tx, &lineage).await?;

    Ok(product_id)
}

async fn product_exists(
    tx: &mut sqlx::Transaction<'_, crate::db::Backend>,
    product_id: &str,
) -> Result<bool, CatalogError> {
    let found = sqlx::query("SELECT 1 FROM catalog_products WHERE product_id = $1")
        .bind(product_id)
        .fetch_optional(&mut **tx)
        .await?;
    Ok(found.is_some())
}

async fn insert_edge(
    tx: &mut sqlx::Transaction<'_, crate::db::Backend>,
    product_id: &str,
    input_product_id: &str,
    role: &str,
) -> Result<(), CatalogError> {
    sqlx::query(
        r#"
        INSERT INTO catalog_product_inputs (product_id, input_product_id, role)
        VALUES ($1, $2, $3) ON CONFLICT DO NOTHING"#,
    )
    .bind(product_id)
    .bind(input_product_id)
    .bind(role)
    .execute(&mut **tx)
    .await?;
    Ok(())
}

/// Look up a single product by id.
pub async fn get_product(
    pool: &DbPool,
    product_id: &str,
) -> Result<Option<RegisteredProduct>, CatalogError> {
    get_visible_product(pool, product_id, None).await
}

// SQL alias p always denotes a catalog product. Apply before aggregation,
// ordering and paging. Only trusted in-process jobs and unlocked local
// requests may read unassigned products. A field takes precedence over farm.
pub(crate) const VISIBLE_PRODUCT: &str = "(? IS NULL OR
 EXISTS (SELECT 1 FROM fields f WHERE f.field_id=p.field_id AND f.owner=?) OR
 (p.field_id IS NULL AND EXISTS (SELECT 1 FROM farms a WHERE a.farm_id=p.farm_id AND a.owner=?)))";

pub(crate) async fn get_visible_product(
    pool: &DbPool,
    product_id: &str,
    org: Option<&str>,
) -> Result<Option<RegisteredProduct>, CatalogError> {
    let sql =
        format!("SELECT p.* FROM catalog_products p WHERE {VISIBLE_PRODUCT} AND p.product_id=?");
    let sql = crate::db::parameters(&sql);
    let row = sqlx::query(&sql)
        .bind(org)
        .bind(org)
        .bind(org)
        .bind(product_id)
        .fetch_optional(pool)
        .await?;
    row.map(row_to_product).transpose()
}

/// List products matching `filter`, most recent first.
pub async fn list_products(
    pool: &DbPool,
    filter: &ProductFilter,
) -> Result<Vec<RegisteredProduct>, CatalogError> {
    list_visible_products(pool, filter, None).await
}

pub(crate) async fn list_visible_products(
    pool: &DbPool,
    filter: &ProductFilter,
    org: Option<&str>,
) -> Result<Vec<RegisteredProduct>, CatalogError> {
    let mut sql = format!("SELECT p.* FROM catalog_products p WHERE {VISIBLE_PRODUCT}");
    // Bind values are appended in the same order the placeholders are pushed.
    if filter.farm_id.is_some() {
        sql.push_str(" AND farm_id = ?");
    }
    if filter.field_id.is_some() {
        sql.push_str(" AND field_id = ?");
    }
    if filter.season_id.is_some() {
        sql.push_str(" AND season_id = ?");
    }
    if filter.scene_id.is_some() {
        sql.push_str(" AND scene_id = ?");
    }
    if filter.source_id.is_some() {
        sql.push_str(" AND source_id = ?");
    }
    if filter.level.is_some() {
        sql.push_str(" AND level = ?");
    }
    if filter.kind.is_some() {
        sql.push_str(" AND kind = ?");
    }
    if filter.status.is_some() {
        sql.push_str(" AND status = ?");
    }
    if filter.temporal_start.is_some() {
        sql.push_str(" AND temporal_end >= ?");
    }
    if filter.temporal_end.is_some() {
        sql.push_str(" AND temporal_start <= ?");
    }
    if filter.bbox.is_some() {
        // Intersection of two axis-aligned boxes.
        sql.push_str(
            " AND bbox_min_x IS NOT NULL AND bbox_min_x <= ? AND bbox_max_x >= ? \
             AND bbox_min_y <= ? AND bbox_max_y >= ?",
        );
    }
    sql.push_str(" ORDER BY created_at DESC, product_id ASC");

    let sql = crate::db::parameters(&sql);
    let mut query = sqlx::query(&sql).bind(org).bind(org).bind(org);
    if let Some(v) = &filter.farm_id {
        query = query.bind(v);
    }
    if let Some(v) = &filter.field_id {
        query = query.bind(v);
    }
    if let Some(v) = &filter.season_id {
        query = query.bind(v);
    }
    if let Some(v) = &filter.scene_id {
        query = query.bind(v);
    }
    if let Some(v) = &filter.source_id {
        query = query.bind(v);
    }
    if let Some(v) = &filter.level {
        query = query.bind(v.as_str());
    }
    if let Some(v) = &filter.kind {
        query = query.bind(v);
    }
    if let Some(v) = &filter.status {
        query = query.bind(v);
    }
    if let Some(v) = &filter.temporal_start {
        query = query.bind(v);
    }
    if let Some(v) = &filter.temporal_end {
        query = query.bind(v);
    }
    if let Some([min_x, min_y, max_x, max_y]) = &filter.bbox {
        // product.min_x <= filter.max_x AND product.max_x >= filter.min_x, etc.
        query = query.bind(max_x).bind(min_x).bind(max_y).bind(min_y);
    }

    let rows = query.fetch_all(pool).await?;
    rows.into_iter().map(row_to_product).collect()
}

/// Direct input edges of `product_id` (one hop). Recursive backward tracing is
/// provided by the provenance layer in Track A batch 3.
pub async fn trace_inputs(
    pool: &DbPool,
    product_id: &str,
) -> Result<Vec<ProductInputEdge>, CatalogError> {
    let rows = sqlx::query(
        "SELECT input_product_id, role FROM catalog_product_inputs WHERE product_id = $1",
    )
    .bind(product_id)
    .fetch_all(pool)
    .await?;
    Ok(rows
        .into_iter()
        .map(|row| ProductInputEdge {
            input_product_id: row.get("input_product_id"),
            role: row.get("role"),
        })
        .collect())
}

/// Mark `old_product_id` as superseded by `new_product_id`.
pub async fn supersede_product(
    pool: &DbPool,
    old_product_id: &str,
    new_product_id: &str,
) -> Result<(), CatalogError> {
    sqlx::query(
        "UPDATE catalog_products SET status = 'superseded', superseded_by = $1 WHERE product_id = $2",
    )
    .bind(new_product_id)
    .bind(old_product_id)
    .execute(pool)
    .await?;
    Ok(())
}

/// Product status for one that failed the QA gate (an allowed value of the
/// `catalog_products.status` CHECK constraint): present in the graph for
/// audit/lineage but excluded from `status = 'registered'` queries (serving and
/// downstream fan-out), so low-quality data does not propagate.
pub const STATUS_FAILED_QA: &str = "failed_qa";

/// Zero disables the minimum threshold. Supplied scores must still be probabilities.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct QaPolicy {
    pub min_confidence: f64,
}

/// The QA gate's decision for a product.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum QaVerdict {
    Pass,
    Quarantine { reason: String },
}

/// Evaluate a product's `confidence` against `policy`. When the gate is
/// enabled, missing quality evidence fails closed: an unmeasured product must
/// not enter automated downstream decisions.
pub fn qa_verdict(confidence: Option<f64>, policy: &QaPolicy) -> QaVerdict {
    match confidence {
        Some(score) if !(0.0..=1.0).contains(&score) => QaVerdict::Quarantine {
            reason: "confidence must be finite and between zero and one".into(),
        },
        None if policy.min_confidence > 0.0 => QaVerdict::Quarantine {
            reason: "confidence is unknown".to_string(),
        },
        Some(score) if score < policy.min_confidence => QaVerdict::Quarantine {
            reason: format!(
                "confidence {score:.3} below minimum {:.3}",
                policy.min_confidence
            ),
        },
        _ => QaVerdict::Pass,
    }
}

/// Mark a product as `failed_qa` so it is excluded from `registered` queries.
pub async fn quarantine_product(pool: &DbPool, product_id: &str) -> Result<(), CatalogError> {
    sqlx::query("UPDATE catalog_products SET status = $1 WHERE product_id = $2")
        .bind(STATUS_FAILED_QA)
        .bind(product_id)
        .execute(pool)
        .await?;
    Ok(())
}

/// Delete a product's on-disk artifact to reclaim space (used after a product
/// is superseded, so regenerated rasters don't accumulate unbounded).
///
/// Safety-guarded so it can never delete outside the managed data tree or a
/// still-referenced file:
/// - the product must have a non-empty artifact path;
/// - the resolved path must live under `data_root`;
/// - no other catalog product may still reference the same path (content-
///   addressed products can share a file).
///
/// Returns the removed path, or `None` when nothing was eligible/present. A
/// missing file is treated as already reclaimed (`Ok(None)`), not an error.
pub async fn reclaim_product_artifact(
    pool: &DbPool,
    data_root: &Path,
    product_id: &str,
) -> Result<Option<PathBuf>, CatalogError> {
    let Some(product) = get_product(pool, product_id).await? else {
        return Ok(None);
    };
    let Some(path) = product.path.filter(|p| !p.is_empty()) else {
        return Ok(None);
    };
    let path_buf = PathBuf::from(&path);

    // Never touch a file outside the managed data tree. canonicalize also
    // fails when the file is already gone -> treated as nothing to reclaim.
    let under_root = match (path_buf.canonicalize(), data_root.canonicalize()) {
        (Ok(resolved), Ok(root)) => resolved.starts_with(&root),
        _ => false,
    };
    if !under_root {
        return Ok(None);
    }

    // Never delete an artifact another product still points at.
    let others: i64 = sqlx::query_scalar(
        "SELECT COUNT(*) FROM catalog_products WHERE path = $1 AND product_id != $2",
    )
    .bind(&path)
    .bind(product_id)
    .fetch_one(pool)
    .await?;
    if others > 0 {
        return Ok(None);
    }

    match std::fs::remove_file(&path_buf) {
        Ok(()) => Ok(Some(path_buf)),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(source) => Err(CatalogError::Io { path, source }),
    }
}

fn row_to_product(row: crate::db::DbRow) -> Result<RegisteredProduct, CatalogError> {
    let product_id: String = row.get("product_id");
    let level_str: String = row.get("level");
    let level = ProductLevel::from_str(&level_str).map_err(|_| CatalogError::InvalidLevel {
        product_id: product_id.clone(),
        value: level_str.clone(),
    })?;
    let parameters_json: String = row.get("parameters_json");
    let parameters =
        serde_json::from_str(&parameters_json).map_err(|source| CatalogError::Deserialize {
            what: "parameters",
            source,
        })?;
    let quality_summary = row
        .get::<Option<String>, _>("quality_summary_json")
        .map(|json| {
            serde_json::from_str(&json).map_err(|source| CatalogError::Deserialize {
                what: "quality_summary",
                source,
            })
        })
        .transpose()?;

    let bbox = match (
        row.get::<Option<f64>, _>("bbox_min_x"),
        row.get::<Option<f64>, _>("bbox_min_y"),
        row.get::<Option<f64>, _>("bbox_max_x"),
        row.get::<Option<f64>, _>("bbox_max_y"),
    ) {
        (Some(a), Some(b), Some(c), Some(d)) => Some([a, b, c, d]),
        _ => None,
    };

    Ok(RegisteredProduct {
        product_id,
        level,
        kind: row.get("kind"),
        algorithm_id: row.get("algorithm_id"),
        algorithm_version: row.get("algorithm_version"),
        parameters,
        parameters_hash: row.get("parameters_hash"),
        path: row.get("path"),
        format: row.get("format"),
        checksum_sha256: row.get("checksum_sha256"),
        crs: row.get("crs"),
        bbox,
        gsd_m_per_px: row.get("gsd_m_per_px"),
        temporal_start: row.get("temporal_start"),
        temporal_end: row.get("temporal_end"),
        farm_id: row.get("farm_id"),
        field_id: row.get("field_id"),
        season_id: row.get("season_id"),
        scene_id: row.get("scene_id"),
        source_id: row.get("source_id"),
        quality_mask_product_id: row.get("quality_mask_product_id"),
        confidence: row.get("confidence"),
        confidence_method: row.get("confidence_method"),
        quality_summary,
        status: row.get("status"),
        superseded_by: row.get("superseded_by"),
        provenance_id: row.get("provenance_id"),
        created_at: row.get("created_at"),
    })
}

// --- Sidecar directory registration CLI (Track A batch 8) -------------------

/// Outcome of walking a directory of `*.product_record.json` sidecars and
/// registering each into the catalog.
#[derive(Debug, Default)]
pub struct CatalogRegisterReport {
    /// Catalog product ids registered (or already present).
    pub registered: Vec<String>,
    /// Sidecars that could not be registered: `(sidecar_path, reason)`.
    pub failed: Vec<(String, String)>,
}

/// Recursively collect `*.product_record.json` sidecar file paths under `dir`.
fn collect_sidecar_paths(dir: &std::path::Path) -> std::io::Result<Vec<std::path::PathBuf>> {
    let mut out = Vec::new();
    let mut stack = vec![dir.to_path_buf()];
    while let Some(current) = stack.pop() {
        for entry in std::fs::read_dir(&current)? {
            let path = entry?.path();
            if path.is_dir() {
                stack.push(path);
            } else if path
                .file_name()
                .and_then(|name| name.to_str())
                .is_some_and(|name| name.ends_with(".product_record.json"))
            {
                out.push(path);
            }
        }
    }
    out.sort();
    Ok(out)
}

fn is_mask_kind(kind: &str) -> bool {
    kind.contains("mask")
}

/// Walk `dir` for `*.product_record.json` sidecars and register each draft into
/// the catalog. Registration order respects the dependency graph: lower levels
/// first, masks before the products that reference them, and any draft whose
/// inputs are not yet present is deferred and retried until the set converges.
/// Registration is idempotent, so re-running is safe.
pub async fn register_sidecar_dir(
    pool: &DbPool,
    dir: &std::path::Path,
    created_at: &str,
) -> Result<CatalogRegisterReport, CatalogError> {
    register_sidecars_for_farm(pool, dir, created_at, None).await
}

/// Trusted operator import. Bind unscoped captures to an existing farm,
/// preserving producer IDs and refusing to reassign an existing product.
pub async fn register_sidecars_for_farm(
    pool: &DbPool,
    dir: &Path,
    created_at: &str,
    farm: Option<&str>,
) -> Result<CatalogRegisterReport, CatalogError> {
    if let Some(id) = farm {
        if sqlx::query("SELECT 1 FROM farms WHERE farm_id=$1")
            .bind(id)
            .fetch_optional(pool)
            .await?
            .is_none()
        {
            return Err(CatalogError::UnknownFarm(id.to_string()));
        }
    }
    let mut report = CatalogRegisterReport::default();
    let mut pending: Vec<(std::path::PathBuf, ProductRecordDraft)> = Vec::new();
    for path in collect_sidecar_paths(dir).map_err(sqlx::Error::Io)? {
        match std::fs::read(&path) {
            Ok(bytes) => match serde_json::from_slice::<ProductRecordDraft>(&bytes) {
                Ok(mut draft) => {
                    if let Some(id) = farm {
                        if draft.scope.farm_id.as_deref().is_some_and(|v| v != id)
                            || draft.scope.field_id.is_some()
                        {
                            report.failed.push((path.display().to_string(),"explicit farm import requires an unscoped or matching farm-only sidecar".into()));
                            continue;
                        }
                        draft.scope.farm_id = Some(id.to_string());
                    }
                    pending.push((path, draft));
                }
                Err(err) => report
                    .failed
                    .push((path.to_string_lossy().to_string(), format!("parse: {err}"))),
            },
            Err(err) => report
                .failed
                .push((path.to_string_lossy().to_string(), format!("read: {err}"))),
        }
    }

    // First-pass ordering: level ascending, then masks before non-masks.
    pending.sort_by(|(_, a), (_, b)| {
        a.level
            .cmp(&b.level)
            .then_with(|| is_mask_kind(&b.kind).cmp(&is_mask_kind(&a.kind)))
    });

    // Retry loop: defer drafts whose inputs/mask are not yet registered until a
    // full pass makes no progress.
    loop {
        let mut progressed = false;
        let mut deferred = Vec::new();
        for (path, draft) in std::mem::take(&mut pending) {
            match register_product(pool, &draft, created_at).await {
                Ok(product_id) => {
                    if let Some(id) = farm {
                        let record = get_product(pool, &product_id).await?;
                        if !record.is_some_and(|r| {
                            r.farm_id.as_deref() == Some(id) && r.field_id.is_none()
                        }) {
                            report.failed.push((
                                path.display().to_string(),
                                "existing product belongs to a different scope".into(),
                            ));
                            continue;
                        }
                    }
                    report.registered.push(product_id);
                    progressed = true;
                }
                Err(CatalogError::InputNotFound { .. })
                | Err(CatalogError::MaskNotRegistered { .. }) => {
                    deferred.push((path, draft));
                }
                Err(err) => {
                    report
                        .failed
                        .push((path.to_string_lossy().to_string(), err.to_string()));
                    progressed = true;
                }
            }
        }
        pending = deferred;
        if !progressed || pending.is_empty() {
            break;
        }
    }
    for (path, _) in pending {
        report.failed.push((
            path.to_string_lossy().to_string(),
            "unresolved inputs or mask".to_string(),
        ));
    }
    Ok(report)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn invalid_confidence_is_never_publishable() {
        for score in [f64::NAN, f64::INFINITY, -0.01, 1.01] {
            assert!(matches!(
                qa_verdict(
                    Some(score),
                    &QaPolicy {
                        min_confidence: 0.25
                    }
                ),
                QaVerdict::Quarantine { .. }
            ));
        }
    }

    #[test]
    fn qa_verdict_fails_closed_when_enabled() {
        let policy = QaPolicy {
            min_confidence: 0.5,
        };
        // Measured below threshold -> quarantine with a reason.
        match qa_verdict(Some(0.4), &policy) {
            QaVerdict::Quarantine { reason } => assert!(reason.contains("below minimum")),
            other => panic!("expected quarantine, got {other:?}"),
        }
        // At or above threshold -> pass.
        assert_eq!(qa_verdict(Some(0.5), &policy), QaVerdict::Pass);
        assert_eq!(qa_verdict(Some(0.9), &policy), QaVerdict::Pass);
        match qa_verdict(None, &policy) {
            QaVerdict::Quarantine { reason } => assert!(reason.contains("unknown")),
            other => panic!("expected quarantine, got {other:?}"),
        }
        // Disabled policy (0) accepts everything, including a 0 score.
        let off = QaPolicy {
            min_confidence: 0.0,
        };
        assert_eq!(qa_verdict(Some(0.0), &off), QaVerdict::Pass);
        assert_eq!(qa_verdict(None, &off), QaVerdict::Pass);
    }
}
