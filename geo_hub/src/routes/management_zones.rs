//! Field-owned named boundaries. Store the outline, never a snapshot of its readings.
use super::portal::PortalIdentity;
use crate::{
    error::{AppError, AppResult},
    state::AppState,
    zone_history::Zone,
};
use axum::{
    extract::{Path, State},
    http::{header, StatusCode},
    response::IntoResponse,
    Json,
};
use serde::{Deserialize, Serialize};

#[derive(Deserialize)]
pub struct Draft {
    name: String,
    ring: Vec<[f64; 2]>,
}

#[derive(Deserialize)]
pub struct Edit {
    version: i64,
    archived: bool,
    #[serde(flatten)]
    draft: Draft,
}

#[derive(Serialize, sqlx::FromRow)]
struct Saved {
    zone_id: String,
    name: String,
    #[sqlx(rename = "ring_json", try_from = "String")]
    ring: StoredRing,
    area_ha: f64,
    version: i64,
    #[sqlx(try_from = "i64")]
    archived: StoredFlag,
    updated_at: String,
}

#[derive(Serialize)]
struct StoredRing(Vec<[f64; 2]>);
impl TryFrom<String> for StoredRing {
    type Error = serde_json::Error;
    fn try_from(text: String) -> Result<Self, Self::Error> {
        serde_json::from_str(&text).map(Self)
    }
}
#[derive(Serialize)]
struct StoredFlag(bool);
impl TryFrom<i64> for StoredFlag {
    type Error = &'static str;
    fn try_from(value: i64) -> Result<Self, Self::Error> {
        match value {
            0 => Ok(Self(false)),
            1 => Ok(Self(true)),
            _ => Err("invalid archive flag"),
        }
    }
}

const PRIVATE: [(header::HeaderName, &str); 1] = [(header::CACHE_CONTROL, "private, no-store")];

async fn boundary(state: &AppState, org: &str, field: &str) -> AppResult<String> {
    sqlx::query_scalar("SELECT boundary_json FROM fields WHERE owner=$1 AND field_id=$2")
        .bind(org)
        .bind(field)
        .fetch_optional(&state.pool)
        .await
        .map_err(anyhow::Error::from)?
        .ok_or(AppError::NotFound)
}

pub async fn list(
    identity: PortalIdentity,
    State(state): State<AppState>,
    Path(field): Path<String>,
) -> AppResult<impl IntoResponse> {
    boundary(&state, &identity.org_id, &field).await?;
    let rows = sqlx::query_as::<_, Saved>(
        "SELECT * FROM management_zones WHERE org_id=$1 AND field_id=$2 ORDER BY archived,name",
    )
    .bind(&identity.org_id)
    .bind(field)
    .fetch_all(&state.pool)
    .await
    .map_err(anyhow::Error::from)?;
    Ok((PRIVATE, Json(rows)))
}

pub async fn create(
    identity: PortalIdentity,
    State(state): State<AppState>,
    Path(field): Path<String>,
    Json(draft): Json<Draft>,
) -> AppResult<impl IntoResponse> {
    let saved = save(&state, &identity, &field, draft, None).await?;
    Ok((StatusCode::CREATED, PRIVATE, Json(saved)))
}

pub async fn update(
    identity: PortalIdentity,
    State(state): State<AppState>,
    Path((field, id)): Path<(String, String)>,
    Json(edit): Json<Edit>,
) -> AppResult<impl IntoResponse> {
    let saved = save(
        &state,
        &identity,
        &field,
        edit.draft,
        Some((id, edit.version, edit.archived)),
    )
    .await?;
    Ok((PRIVATE, Json(saved)))
}

fn write_error(err: sqlx::Error) -> AppError {
    if err
        .as_database_error()
        .is_some_and(|e| e.is_unique_violation())
    {
        AppError::Conflict("That zone name is already in use. Check archived zones too.".into())
    } else {
        AppError::Anyhow(err.into())
    }
}

async fn save(
    state: &AppState,
    identity: &PortalIdentity,
    field: &str,
    draft: Draft,
    edit: Option<(String, i64, bool)>,
) -> AppResult<Saved> {
    let org = &identity.org_id;
    let raw = boundary(state, org, field).await?;
    let name = draft.name.trim();
    if name.is_empty() || name.chars().count() > 80 || name.chars().any(char::is_control) {
        return Err(AppError::UnprocessableEntity(
            "Use a zone name of 1 to 80 characters.".into(),
        ));
    }
    let ring = serde_json::to_string(&draft.ring).map_err(anyhow::Error::from)?;
    let zone = Zone::new(
        draft.ring,
        &serde_json::from_str(&raw).map_err(anyhow::Error::from)?,
    )
    .map_err(|e| AppError::UnprocessableEntity(e.into()))?;
    let now = chrono::Utc::now().to_rfc3339();
    // Check the same field geometry and owner at the instant of the write.
    // Concurrent edits must match the revision the client originally read.
    let row = if let Some((id, version, archived)) = edit {
        let result = sqlx::query_as::<_, Saved>(
            "UPDATE management_zones SET name=$1,ring_json=$2,area_ha=$3,archived=$4,
             updated_by=$5,updated_at=$6,version=version+1
             WHERE zone_id=$7 AND field_id=$8 AND org_id=$9 AND version=$10
             AND EXISTS(SELECT 1 FROM fields WHERE field_id=$11 AND owner=$12 AND boundary_json=$13)
             RETURNING *",
        )
        .bind(name)
        .bind(ring)
        .bind(zone.area_ha)
        .bind(i64::from(archived))
        .bind(&identity.account_id)
        .bind(now)
        .bind(&id)
        .bind(field)
        .bind(org)
        .bind(version)
        .bind(field)
        .bind(org)
        .bind(&raw)
        .fetch_optional(&state.pool)
        .await
        .map_err(write_error)?;
        if result.is_none() {
            let existing: Option<i64> = sqlx::query_scalar(
                "SELECT version FROM management_zones WHERE zone_id=$1 AND field_id=$2 AND org_id=$3",
            )
            .bind(id)
            .bind(field)
            .bind(org)
            .fetch_optional(&state.pool)
            .await
            .map_err(anyhow::Error::from)?;
            if existing.is_none() {
                return Err(AppError::NotFound);
            }
        }
        result
    } else {
        sqlx::query_as::<_,Saved>(
            "INSERT INTO management_zones(zone_id,field_id,org_id,name,ring_json,area_ha,updated_by,updated_at)
             SELECT $1,field_id,owner,$2,$3,$4,$5,$6 FROM fields WHERE field_id=$7 AND owner=$8 AND boundary_json=$9 RETURNING *")
            .bind(uuid::Uuid::new_v4().to_string()).bind(name).bind(ring).bind(zone.area_ha)
            .bind(&identity.account_id).bind(now).bind(field).bind(org).bind(raw)
            .fetch_optional(&state.pool).await.map_err(write_error)?
    };
    row.ok_or_else(|| {
        AppError::Conflict("The field or zone changed. Reload before editing again.".into())
    })
}
