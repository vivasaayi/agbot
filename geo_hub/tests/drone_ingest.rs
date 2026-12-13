//! Integration tests for the drone-session ingest route (Track A batch 6):
//! `POST /api/ingest/drone-session` commits a scene + L0 capture products via
//! `commit_ingest`, rejects duplicate sessions, and rejects manifests with
//! missing integrity checksums.

use anyhow::Result;
use axum::{
    body::{to_bytes, Body},
    http::{Request, StatusCode},
    Router,
};
use geo_hub::catalog::{self, ProductFilter};
use geo_hub::state::AppState;
use geo_hub::{db, server, HubConfig};
use serde_json::json;
use shared::product_graph::ProductLevel;
use std::sync::Arc;
use tempfile::TempDir;
use tower::util::ServiceExt;

const ABC: &str = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"; // pragma: allowlist secret - SHA256 of abc

async fn router(tmp: &TempDir) -> Result<(Router, db::DbPool)> {
    let db_path = tmp.path().join("drone_route.db");
    let config = HubConfig {
        database_url: format!("sqlite://{}?mode=rwc", db_path.display()),
        data_root: tmp.path().join("data"),
        ..HubConfig::default()
    };
    config.ensure_data_dirs()?;
    let dir = config.data_root.join("scenes/s1");
    std::fs::create_dir_all(&dir)?;
    std::fs::write(dir.join("cap-1.tif"), b"abc")?;
    std::fs::write(dir.join("cap-2.tif"), b"xyz")?;
    let pool = db::connect_pool(&config).await?;
    let state = AppState {
        pool: pool.clone(),
        config: Arc::new(config),
        scene_search_cache: Default::default(),
    };
    Ok((server::build_router(state), pool))
}

fn manifest(session: &str, checksum: &str) -> serde_json::Value {
    json!({
        "source_id": "drone-1",
        "session_id": session,
        "platform": "quad-x",
        "sensor": "multispectral",
        "scene": {
            "scene_id": format!("scene-{session}"),
            "sensor": "multispectral",
            "acquired_at": "2026-06-01T00:00:00Z",
            "data_path": "s1",
            "metadata_json": "{}"
        },
        "captures": [{
            "capture_id": "cap-1",
            "kind": "multispectral_capture",
            "file_path": "cap-1.tif",
            "checksum_sha256": checksum,
            "size_bytes": 3,
            "captured_at": "2026-06-01T00:00:00Z"
        }]
    })
}

async fn post(app: &Router, body: serde_json::Value) -> Result<(StatusCode, serde_json::Value)> {
    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .method("POST")
                .uri("/api/ingest/drone-session")
                .header("content-type", "application/json")
                .body(Body::from(serde_json::to_vec(&body)?))?,
        )
        .await?;
    let status = response.status();
    let bytes = to_bytes(response.into_body(), 64 * 1024).await?;
    let value = serde_json::from_slice(&bytes).unwrap_or(serde_json::Value::Null);
    Ok((status, value))
}

#[tokio::test]
async fn drone_session_commits_scene_and_l0_captures() -> Result<()> {
    let tmp = TempDir::new()?;
    let (app, pool) = router(&tmp).await?;

    let (status, receipt) = post(&app, manifest("sess-1", ABC)).await?;
    assert_eq!(status, StatusCode::OK, "receipt: {receipt}");
    assert_eq!(receipt["scene_id"], "scene-sess-1");
    assert_eq!(receipt["product_ids"].as_array().unwrap().len(), 1);

    // The capture is an L0 catalog product, and the source is registered.
    let products = catalog::list_products(
        &pool,
        &ProductFilter {
            level: Some(ProductLevel::L0),
            ..ProductFilter::default()
        },
    )
    .await?;
    assert_eq!(products.len(), 1);
    assert_eq!(products[0].kind, "multispectral_capture");

    // Replacing the operator's file must not change the verified artifact.
    std::fs::write(tmp.path().join("data/scenes/s1/cap-1.tif"), b"xyz")?;
    assert_eq!(std::fs::read(products[0].path.as_ref().unwrap())?, b"abc");
    assert_eq!(products[0].checksum_sha256.as_deref(), Some(ABC));
    let source_count: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM catalog_sources")
        .fetch_one(&pool)
        .await?;
    assert_eq!(source_count, 1);
    Ok(())
}

#[tokio::test]
async fn duplicate_session_is_rejected() -> Result<()> {
    let tmp = TempDir::new()?;
    let (app, _pool) = router(&tmp).await?;

    let (first, _) = post(&app, manifest("sess-1", ABC)).await?;
    assert_eq!(first, StatusCode::OK);
    let (second, _) = post(&app, manifest("sess-1", ABC)).await?;
    assert_eq!(
        second,
        StatusCode::BAD_REQUEST,
        "re-ingesting a session is rejected"
    );
    Ok(())
}

#[tokio::test]
async fn missing_checksum_is_rejected() -> Result<()> {
    let tmp = TempDir::new()?;
    let (app, _pool) = router(&tmp).await?;

    let (status, _) = post(&app, manifest("sess-1", "")).await?;
    assert_eq!(
        status,
        StatusCode::BAD_REQUEST,
        "a capture without a checksum is rejected"
    );
    Ok(())
}

fn pair() -> serde_json::Value {
    use sha2::{Digest, Sha256};
    let mut m = manifest("pair", ABC);
    let mut second = m["captures"][0].clone();
    second["capture_id"] = json!("cap-2");
    second["file_path"] = json!("cap-2.tif");
    second["checksum_sha256"] = json!(format!("{:x}", Sha256::digest(b"xyz")));
    m["captures"].as_array_mut().unwrap().push(second);
    m
}

async fn assert_empty(pool: &db::DbPool) -> Result<()> {
    for table in [
        "drone_sessions",
        "catalog_sources",
        "catalog_products",
        "scenes",
        "provenance_lineage_records",
    ] {
        let count: i64 = sqlx::query_scalar(&format!("SELECT count(*) FROM {table}"))
            .fetch_one(pool)
            .await?;
        assert_eq!(count, 0, "partial write to {table}");
    }
    Ok(())
}

#[tokio::test]
async fn bad_second_capture_cannot_leave_partial_session() -> Result<()> {
    let tmp = TempDir::new()?;
    let (app, pool) = router(&tmp).await?;
    std::fs::write(tmp.path().join("data/scenes/outside.tif"), b"xyz")?;
    for (key, value) in [
        ("checksum_sha256", json!(ABC)),
        ("size_bytes", json!(4)),
        ("capture_id", json!("cap-1")),
        ("file_path", json!("../outside.tif")),
        ("file_path", json!("missing.tif")),
        ("file_path", json!(".")),
    ] {
        let mut m = pair();
        m["captures"][1][key] = value;
        assert_eq!(post(&app, m).await?.0, StatusCode::BAD_REQUEST, "{key}");
        assert_empty(&pool).await?;
    }
    assert_eq!(post(&app, pair()).await?.0, StatusCode::OK);
    Ok(())
}

#[tokio::test]
async fn failed_registration_rolls_back_source_scene_and_lineage() -> Result<()> {
    let tmp = TempDir::new()?;
    let (app, pool) = router(&tmp).await?;
    sqlx::query("CREATE TRIGGER reject_second BEFORE INSERT ON catalog_products WHEN (SELECT count(*) FROM catalog_products)>0 BEGIN SELECT RAISE(ABORT,'fixture'); END").execute(&pool).await?;
    assert_eq!(
        post(&app, pair()).await?.0,
        StatusCode::INTERNAL_SERVER_ERROR
    );
    assert_empty(&pool).await?;
    sqlx::query("DROP TRIGGER reject_second")
        .execute(&pool)
        .await?;
    assert_eq!(post(&app, pair()).await?.0, StatusCode::OK);
    Ok(())
}

#[tokio::test]
async fn concurrent_replays_have_one_winner_even_with_new_scene_ids() -> Result<()> {
    let tmp = TempDir::new()?;
    let (app, pool) = router(&tmp).await?;
    let mut other = pair();
    other["scene"]["scene_id"] = json!("renamed");
    other["captures"][0]["capture_id"] = json!("other-a");
    other["captures"][1]["capture_id"] = json!("other-b");
    let (a, b) = tokio::join!(post(&app, pair()), post(&app, other));
    let mut codes = [a?.0, b?.0];
    codes.sort();
    assert_eq!(codes, [StatusCode::OK, StatusCode::BAD_REQUEST]);
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM catalog_products")
        .fetch_one(&pool)
        .await?;
    assert_eq!(count, 2);
    Ok(())
}

#[tokio::test]
async fn upgrade_preserves_replay_guard_and_existing_scene() -> Result<()> {
    let tmp = TempDir::new()?;
    let (app, pool) = router(&tmp).await?;
    assert_eq!(post(&app, pair()).await?.0, StatusCode::OK);
    let original: String =
        sqlx::query_scalar("SELECT data_path FROM scenes WHERE scene_id='scene-pair'")
            .fetch_one(&pool)
            .await?;
    // A version 5 catalog has the L0 manifest parameters but no session ledger.
    sqlx::query("DROP TABLE drone_sessions; PRAGMA user_version=5;")
        .execute(&pool)
        .await?;
    drop(app);
    pool.close().await;
    let (app, pool) = router(&tmp).await?;
    let mut replay = pair();
    replay["scene"]["scene_id"] = json!("renamed");
    assert_eq!(post(&app, replay).await?.0, StatusCode::BAD_REQUEST);
    let mut collision = pair();
    collision["session_id"] = json!("different");
    assert_eq!(post(&app, collision).await?.0, StatusCode::BAD_REQUEST);
    let after: String =
        sqlx::query_scalar("SELECT data_path FROM scenes WHERE scene_id='scene-pair'")
            .fetch_one(&pool)
            .await?;
    assert_eq!(after, original);
    assert_eq!(
        std::fs::read_dir(tmp.path().join("data/drone-captures"))?.count(),
        1
    );
    let sessions: i64 = sqlx::query_scalar("SELECT count(*) FROM drone_sessions")
        .fetch_one(&pool)
        .await?;
    assert_eq!(sessions, 1);
    Ok(())
}

#[cfg(unix)]
#[tokio::test]
async fn linked_input_cannot_be_registered_as_local_capture() -> Result<()> {
    let tmp = TempDir::new()?;
    let (app, pool) = router(&tmp).await?;
    let outside = tmp.path().join("outside.tif");
    std::fs::write(&outside, b"abc")?;
    std::os::unix::fs::symlink(outside, tmp.path().join("data/scenes/s1/link.tif"))?;
    let mut m = manifest("link", ABC);
    m["captures"][0]["file_path"] = json!("link.tif");
    assert_eq!(post(&app, m).await?.0, StatusCode::BAD_REQUEST);
    assert_empty(&pool).await?;
    Ok(())
}
