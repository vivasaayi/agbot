//! Saved field zones must survive a restart without crossing tenants.
use anyhow::Result;
use axum::{
    body::{to_bytes, Body},
    http::Request,
    Router,
};
use chrono::{Duration, Utc};
use geo_hub::{db, portal_auth::hash_token, server, state::AppState, HubConfig};
use serde_json::{json, Value};
use std::sync::Arc;
use tower::ServiceExt;

const URL: &str = "/api/portal/fields/field-1/zones";

async fn open(config: &HubConfig) -> Result<Router> {
    let pool = db::connect_pool(config).await?;
    Ok(server::build_router(AppState {
        pool,
        config: Arc::new(config.clone()),
        scene_search_cache: Default::default(),
    }))
}

async fn call(
    app: &Router,
    method: &str,
    path: &str,
    token: &str,
    body: Value,
    status: u16,
) -> Result<Value> {
    let mut req = Request::builder()
        .uri(path)
        .method(method)
        .header("content-type", "application/json");
    if !token.is_empty() {
        req = req.header("authorization", format!("Bearer {token}"));
    }
    let res = app
        .clone()
        .oneshot(req.body(Body::from(body.to_string()))?)
        .await?;
    let code = res.status();
    let bytes = to_bytes(res.into_body(), 65536).await?;
    assert_eq!(
        code.as_u16(),
        status,
        "{method} {path}: {}",
        String::from_utf8_lossy(&bytes)
    );
    Ok(serde_json::from_slice(&bytes).unwrap_or_default())
}

#[tokio::test]
async fn management_zones_validate_ownership_versions_and_reopening() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let config = HubConfig {
        database_url: format!(
            "sqlite://{}?mode=rwc",
            tmp.path().join("zones.db").display()
        ),
        data_root: tmp.path().join("data"),
        ..Default::default()
    };
    config.ensure_data_dirs()?;
    let pool = db::connect_pool(&config).await?;
    for org in ["east", "west"] {
        sqlx::query("INSERT INTO marketplace_accounts(account_id,org_id,party_type,role_refs_json,status,created_at,updated_at) VALUES (?,?,'farmer','[]','active',datetime('now'),datetime('now'))").bind(org).bind(org).execute(&pool).await?;
        sqlx::query("INSERT INTO portal_sessions(session_id,token_hash,account_id,org_id,created_at,expires_at,last_seen_at) VALUES(?,?,?,?,datetime('now'),?,datetime('now'))").bind(org).bind(hash_token(org)).bind(org).bind(org).bind((Utc::now()+Duration::days(1)).to_rfc3339()).execute(&pool).await?;
    }
    let boundary = json!({"type":"Polygon","coordinates":[[[0,0],[1,0],[1,1],[0,1],[0,0]]]});
    for id in ["field-1", "field-2"] {
        sqlx::query("INSERT INTO fields(field_id,owner,name,boundary_json,created_at) VALUES (?,'east','Field',?,datetime('now'))").bind(id).bind(boundary.to_string()).execute(&pool).await?;
    }
    pool.close().await;
    let app = open(&config).await?;
    let ring = json!([[0.01, 0.01], [0.02, 0.01], [0.02, 0.02], [0.01, 0.01]]);
    let draft = json!({"name":"  South strip  ","ring":ring});
    call(&app, "GET", URL, "", Value::Null, 401).await?;
    call(&app, "POST", URL, "west", draft.clone(), 404).await?;
    call(
        &app,
        "POST",
        URL,
        "east",
        json!({"name":" ","ring":ring}),
        422,
    )
    .await?;
    call(
        &app,
        "POST",
        URL,
        "east",
        json!({"name":"Outside","ring":[[0,0],[2,0],[2,2],[0,0]]}),
        422,
    )
    .await?;
    let saved = call(&app, "POST", URL, "east", draft.clone(), 201).await?;
    assert_eq!(saved["name"], "South strip");
    assert_eq!(saved["version"], 1);
    assert!(saved["area_ha"].as_f64().unwrap() > 0.);
    call(&app, "POST", URL, "east", draft, 409).await?;
    let path = format!("{URL}/{}", saved["zone_id"].as_str().unwrap());
    drop(app);
    let app = open(&config).await?;
    let list = call(&app, "GET", URL, "east", Value::Null, 200).await?;
    assert_eq!(list, json!([saved]));
    call(&app, "GET", URL, "west", Value::Null, 404).await?;
    let edit = json!({"name":"Lower strip","version":1,"ring":ring,"archived":false});
    call(&app, "PUT", &path, "west", edit.clone(), 404).await?;
    call(
        &app,
        "PUT",
        &path.replace("field-1", "field-2"),
        "east",
        edit.clone(),
        404,
    )
    .await?;
    let updated = call(&app, "PUT", &path, "east", edit.clone(), 200).await?;
    assert_eq!(updated["name"], "Lower strip");
    assert_eq!(updated["version"], 2);
    call(&app, "PUT", &path, "east", edit, 409).await?;
    let archived = call(
        &app,
        "PUT",
        &path,
        "east",
        json!({"name":"Lower strip","version":2,"ring":ring,"archived":true}),
        200,
    )
    .await?;
    assert_eq!(archived["archived"], true);
    let restored = call(
        &app,
        "PUT",
        &path,
        "east",
        json!({"name":"Lower strip","version":3,"ring":ring,"archived":false}),
        200,
    )
    .await?;
    assert_eq!(restored["archived"], false);
    assert_eq!(restored["version"], 4);
    Ok(())
}
