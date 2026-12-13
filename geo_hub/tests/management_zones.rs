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
    let config = fixture(&tmp).await?;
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

async fn fixture(tmp: &tempfile::TempDir) -> Result<HubConfig> {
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
    Ok(config)
}

#[tokio::test]
async fn gis_reads_share_organization_scope() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let mut config = fixture(&tmp).await?;
    config.security.require_session = true;
    let pool = db::connect_pool(&config).await?;
    sqlx::query("INSERT INTO farms(farm_id,owner,name,created_at) VALUES ('farm','west','West',datetime('now'))").execute(&pool).await?;
    sqlx::query("INSERT INTO scenes(scene_id,owner,field_id,sensor,acquired_at,data_path,metadata_json,created_at) VALUES ('east-scene','unassigned','field-1','test',datetime('now'),'fixture','{}',datetime('now'))").execute(&pool).await?;
    for (key, field, farm) in [
        ("east-product", Some("field-1"), None),
        ("west-product", None, Some("farm")),
        ("unassigned", None, None),
    ] {
        sqlx::query("INSERT INTO catalog_products(product_id,level,kind,algorithm_id,algorithm_version,parameters_json,parameters_hash,field_id,farm_id,bbox_min_x,bbox_min_y,bbox_max_x,bbox_max_y,temporal_start,temporal_end,created_at) VALUES (?, 'l2','ndvi','fixture','1','{}',?,?,?,0,0,1,1,'2026-01-01T00:00:00Z','2026-01-01T00:00:00Z',datetime('now'))")
        .bind(key).bind(key).bind(field).bind(farm).execute(&pool).await?;
    }
    pool.close().await;
    let app = open(&config).await?;
    for (org, key) in [("east", "east-product"), ("west", "west-product")] {
        let rows = call(&app, "GET", "/api/catalog/products", org, Value::Null, 200).await?;
        assert_eq!(rows.as_array().unwrap().len(), 1);
        assert_eq!(rows[0]["product_id"], key);
        for method in ["GET", "POST"] {
            let items = call(&app, method, "/api/stac/search", org, json!({}), 200).await?;
            assert_eq!(items["features"].as_array().unwrap().len(), 1);
            assert_eq!(items["features"][0]["id"], key);
        }
    }
    let scenes = call(&app, "GET", "/api/scenes", "east", Value::Null, 200).await?;
    assert_eq!(scenes[0]["scene_id"], "east-scene");
    assert_eq!(
        call(&app, "GET", "/api/scenes", "west", Value::Null, 200).await?,
        json!([])
    );
    for path in [
        "/api/scenes/east-scene",
        "/api/scenes/east-scene/audit",
        "/api/scenes/east-scene/annotations",
        "/api/fields/field-1/scenes",
        "/api/fields/field-1/scene-change-advisories",
        "/api/catalog/products/east-product",
        "/api/stac/collections/ndvi/items/east-product",
        "/api/catalog/products/east-product/tiles/0/0/0.png",
        "/api/fields/field-1/timeseries?metric=sat.ndvi.mean",
        "/api/fields/field-1/timeseries/summary?metric=sat.ndvi.mean",
        "/api/fields/field-1/timeseries/metrics",
    ] {
        call(&app, "GET", path, "west", Value::Null, 404).await?;
        call(&app, "GET", path, "", Value::Null, 401).await?;
    }
    Ok(())
}

#[tokio::test]
async fn monitoring_sources_are_bound_to_the_signed_in_field_owner() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let mut config = fixture(&tmp).await?;
    config.security.require_session = true;
    let app = open(&config).await?;
    let device = json!({"org_id":"west","field_id":"field-1","device_id":"probe","sensor_type":"soil_moisture","position":{"latitude":0.3,"longitude":0.3,"crs":"EPSG:4326"},"calibration_profile_ref":"fixture"});
    let devices = "/api/soil-iot/devices";
    call(&app, "POST", devices, "west", device.clone(), 404).await?;
    let saved = call(&app, "POST", devices, "east", device, 200).await?;
    assert_eq!(saved["org_id"], "east");
    assert_eq!(
        call(
            &app,
            "GET",
            "/api/soil-iot/devices?org_id=east",
            "west",
            Value::Null,
            200
        )
        .await?,
        json!([])
    );
    call(
        &app,
        "GET",
        "/api/soil-iot/devices/probe/config-pushes",
        "west",
        Value::Null,
        404,
    )
    .await?;
    for entity in [
        "field:field-1",
        "field:field-1:zone:zone:test",
        "device:probe",
    ] {
        let url = format!("/api/time-series/points?entity_ref={entity}");
        call(&app, "GET", &url, "east", Value::Null, 200).await?;
        call(&app, "GET", &url, "west", Value::Null, 404).await?;
    }
    let weather = json!({"field_id":"field-1","provider":"sample","latitude":0.3,"longitude":0.3});
    call(
        &app,
        "POST",
        "/api/weather/forecasts/pull",
        "west",
        weather.clone(),
        404,
    )
    .await?;
    call(
        &app,
        "POST",
        "/api/weather/forecasts/pull",
        "east",
        weather,
        422,
    )
    .await?;
    call(
        &app,
        "POST",
        "/api/satellite/derive",
        "west",
        json!({"field_id":"field-1","aoi":[0,0,1,1],"index":"ndvi"}),
        404,
    )
    .await?;
    for path in [
        "/api/weather/forecasts",
        "/api/weather/fetch-failures",
        "/api/water-management/moisture-readings",
        "/api/water-management/moisture-reading-rejections",
    ] {
        assert_eq!(
            call(&app, "GET", path, "west", Value::Null, 200).await?,
            json!([])
        );
    }
    Ok(())
}

#[tokio::test]
async fn job_lists_and_retries_respect_field_ownership() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let mut config = fixture(&tmp).await?;
    config.security.require_session = true;
    let pool = db::connect_pool(&config).await?;
    sqlx::query("INSERT INTO pipeline_jobs(job_id,job_key,kind,field_id,payload_json,status,run_after,created_at,updated_at)
    VALUES ('job','key','discover','field-1','{}','dead',datetime('now'),datetime('now'),datetime('now'))").execute(&pool).await?;
    pool.close().await;
    let app = open(&config).await?;
    let jobs = "/api/pipeline/jobs";
    assert_eq!(
        call(&app, "GET", jobs, "west", Value::Null, 200).await?["jobs"],
        json!([])
    );
    let path = "/api/pipeline/jobs/job";
    call(&app, "GET", path, "west", Value::Null, 404).await?;
    call(
        &app,
        "POST",
        "/api/pipeline/jobs/job/retry",
        "west",
        Value::Null,
        404,
    )
    .await?;
    assert_eq!(
        call(&app, "GET", path, "east", Value::Null, 200).await?["status"],
        "dead"
    );
    Ok(())
}

#[tokio::test]
async fn raw_catalog_publication_requires_a_trusted_producer() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let mut config = fixture(&tmp).await?;
    config.security.require_session = true;
    let app = open(&config).await?;
    let draft = json!({
        "level": "l2", "kind":"ndvi", "algorithm_id":"ndvi.compute",
        "algorithm_version":"1.0.0", "parameters":{}, "inputs":[],
        "scope":{"field_id":"field-1","temporal_start":"2026-01-01T00:00:00Z","temporal_end":"2026-01-01T00:00:00Z"}
    });
    // A portal login does not confer permission to publish arbitrary artifacts,
    // even for the owner of the field.
    for org in ["west", "east"] {
        call(
            &app,
            "POST",
            "/api/catalog/products",
            org,
            draft.clone(),
            403,
        )
        .await?;
    }
    let pool = db::connect_pool(&config).await?;
    let count: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM catalog_products")
        .fetch_one(&pool)
        .await?;
    assert_eq!(count, 0);
    Ok(())
}

#[tokio::test]
async fn source_metadata_and_provenance_are_isolated() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let mut config = fixture(&tmp).await?;
    config.security.require_session = true;
    let pool = db::connect_pool(&config).await?;
    sqlx::query("INSERT INTO scene_ingests(scene_id,status,status_reason,updated_at) VALUES ('private','failed','provider detail',datetime('now'))").execute(&pool).await?;
    for (id, field, inputs) in [
        ("visible", Some("field-1"), "[]"),
        ("private", None, "[]"),
        ("mixed", Some("field-1"), r#"["private"]"#),
    ] {
        sqlx::query("INSERT INTO catalog_sources(source_id,source_kind,config_json,registered_at) VALUES (?, 'satellite','{\"secret\":true}',datetime('now'))").bind(id).execute(&pool).await?;
        sqlx::query("INSERT INTO catalog_products(product_id,level,kind,algorithm_id,algorithm_version,parameters_json,parameters_hash,field_id,source_id,temporal_start,temporal_end,created_at) VALUES (?, 'l2','ndvi','fixture','1','{}',?,?,?,datetime('now'),datetime('now'),datetime('now'))")
            .bind(id).bind(id).bind(field).bind(id).execute(&pool).await?;
        sqlx::query("INSERT INTO provenance_lineage_records(artifact_id,kind,inputs_json,method,parameters_json,operator,actor_id,actor_kind,created_at) VALUES (?,'product',?,'derive','{}','test','test','operator',datetime('now'))").bind(id).bind(inputs).execute(&pool).await?;
    }
    pool.close().await;
    let app = open(&config).await?;
    let sources = call(
        &app,
        "GET",
        "/api/catalog/sources",
        "east",
        Value::Null,
        200,
    )
    .await?;
    assert_eq!(sources.as_array().unwrap().len(), 2);
    assert!(sources
        .as_array()
        .unwrap()
        .iter()
        .all(|s| s["config"].is_null() && s["source_id"] != "private"));
    assert_eq!(
        call(
            &app,
            "GET",
            "/api/catalog/sources",
            "west",
            Value::Null,
            200
        )
        .await?,
        json!([])
    );
    for endpoint in ["lineage", "trace"] {
        let path = format!("/api/provenance/{endpoint}/visible");
        call(&app, "GET", &path, "east", Value::Null, 200).await?;
        call(&app, "GET", &path, "west", Value::Null, 404).await?;
        call(
            &app,
            "GET",
            &format!("/api/provenance/{endpoint}/mixed"),
            "east",
            Value::Null,
            404,
        )
        .await?;
    }
    let health = call(&app, "GET", "/api/ingest/health", "", Value::Null, 200).await?;
    assert!(health["last_error"].is_null());
    Ok(())
}

#[tokio::test]
async fn global_operations_require_operator_credentials() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let mut config = fixture(&tmp).await?;
    config.security.require_session = true;
    config.security.admin_token = Some("test-operator".into());
    let app = open(&config).await?;
    for path in ["/api/provenance/lineage", "/api/provenance/audit"] {
        call(&app, "GET", path, "east", Value::Null, 401).await?;
        call(&app, "GET", path, "test-operator", Value::Null, 200).await?;
    }
    for path in [
        "/api/ingest/hls/register",
        "/api/ingest/drone-session",
        "/api/terrain/derive",
        "/api/ingest/elevation",
        "/api/ingest/landsat/derive",
        "/api/ingest/sen2cor/index/derive",
        "/api/ingest/sen2cor/ndvi/derive",
        "/api/landcover/reference/register",
        "/api/drought-management/chirps/register",
        "/api/water-management/jrc/register",
        "/api/water-management/sentinel1/register",
    ] {
        call(&app, "POST", path, "east", json!({}), 401).await?;
    }
    config.security.require_session = false;
    config.runtime_mode = geo_hub::config::HubRuntimeMode::Live;
    config.security.admin_token = None;
    let live = open(&config).await?;
    call(
        &live,
        "POST",
        "/api/ingest/hls/register",
        "",
        json!({}),
        403,
    )
    .await?;
    call(&live, "GET", "/api/catalog/sources", "", Value::Null, 401).await?;
    Ok(())
}

#[tokio::test]
async fn temporal_pages_are_bounded_and_scoped() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let mut config = fixture(&tmp).await?;
    config.security.require_session = true;
    let pool = db::connect_pool(&config).await?;
    for id in ["a", "b", "c"] {
        sqlx::query("INSERT INTO time_series_points(entity_ref,metric,t,value_kind,scalar_value,source_ref,created_at) VALUES ('field:field-1','temperature','2026-01-01','scalar',1,?,datetime('now'))").bind(id).execute(&pool).await?;
    }
    let app = open(&config).await?;
    let url = "/api/time-series/points?entity_ref=field:field-1&limit=2";
    let page = call(&app, "GET", url, "east", Value::Null, 200).await?;
    assert_eq!(page["items"].as_array().map(Vec::len), Some(2));
    let next = url::form_urlencoded::Serializer::new(String::new())
        .append_pair("cursor", page["next_cursor"].as_str().unwrap())
        .finish();
    let path = format!("{url}&{next}");
    call(&app, "GET", &path, "west", Value::Null, 404).await?;
    let last = call(&app, "GET", &path, "east", Value::Null, 200).await?;
    assert_eq!(last["items"][0]["source_ref"], "c");
    assert!(last["next_cursor"].is_null());
    call(
        &app,
        "GET",
        &format!("{url}&cursor=bad"),
        "east",
        Value::Null,
        400,
    )
    .await?;
    Ok(())
}

#[tokio::test]
async fn open_meteo_rejects_forged_dates_and_wrong_location() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let config = fixture(&tmp).await?;
    let app = open(&config).await?;
    for input in [
        json!({"field_id":"field-1","latitude":0.4,"longitude":0.4,"provider":"open-meteo","fetched_at":"fake"}),
        json!({"field_id":"field-1","latitude":44.0,"longitude":0.4,"provider":"open-meteo"}),
    ] {
        call(
            &app,
            "POST",
            "/api/weather/forecasts/pull",
            "east",
            input,
            422,
        )
        .await?;
    }
    Ok(())
}

#[tokio::test]
#[ignore = "live Open-Meteo network acceptance at a synthetic field"]
async fn live_forecast_reaches_owned_time_series() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let mut config = fixture(&tmp).await?;
    config.security.require_session = true;
    let pool = db::connect_pool(&config).await?;
    sqlx::query("UPDATE fields SET boundary_json=? WHERE field_id='field-1'").bind(json!({"type":"Polygon","coordinates":[[[-94,41],[-92,41],[-92,43],[-94,43],[-94,41]]]}).to_string()).execute(&pool).await?;
    let app = open(&config).await?;
    let input =
        json!({"field_id":"field-1","provider":"open-meteo","latitude":42.0,"longitude":-93.0});
    let rows = call(
        &app,
        "POST",
        "/api/weather/forecasts/pull",
        "east",
        input,
        200,
    )
    .await?;
    assert_eq!(rows.as_array().unwrap().len(), 24);
    assert_eq!(rows[0]["source"], "open-meteo");
    let url =
        "/api/time-series/points?entity_ref=field:field-1&metric=temperature_celsius&limit=24";
    let result = call(&app, "GET", url, "east", Value::Null, 200).await?;
    assert_eq!(result["items"].as_array().unwrap().len(), 24);
    call(&app, "GET", url, "west", Value::Null, 404).await?;
    Ok(())
}

#[tokio::test]
async fn spatial_endpoint_requires_identity_and_projection() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let config = fixture(&tmp).await?;
    let app = open(&config).await?;
    let path = "/api/spatial/search?bbox=0,0,1,1";
    call(&app, "GET", path, "", Value::Null, 401).await?;
    call(&app, "GET", path, "east", Value::Null, 503).await?;
    call(
        &app,
        "GET",
        "/api/spatial/search?bbox=1,0,0,1",
        "east",
        Value::Null,
        400,
    )
    .await?;
    Ok(())
}

#[tokio::test]
#[ignore = "use scripts/test-spatial-api.py for an isolated PostGIS instance"]
async fn projected_ids_require_current_ownership() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let root = std::path::PathBuf::from(std::env::var("AGBOT_TEST_PG_DIR")?);
    let initial = root.join("initial.db");
    let changed = root.join("changed.db");
    let phase = std::env::var("AGBOT_TEST_PG_PHASE")?;
    if phase == "seed" {
        let config = fixture(&tmp).await?;
        let pool = db::connect_pool(&config).await?;
        sqlx::query("INSERT INTO catalog_products(product_id,level,kind,algorithm_id,algorithm_version,parameters_json,parameters_hash,field_id,crs,bbox_min_x,bbox_min_y,bbox_max_x,bbox_max_y,created_at) VALUES ('p','l2','ndvi','fixture','1','{}','p','field-1','EPSG:4326',0,0,1,1,datetime('now'))").execute(&pool).await?;
        geo_hub::backup::backup_database(&config, &initial).await?;
        return Ok(());
    }
    let file = tmp.path().join("app.db");
    std::fs::copy(
        if phase == "refresh" {
            &changed
        } else {
            &initial
        },
        &file,
    )?;
    let mut config = HubConfig {
        database_url: format!("sqlite://{}?mode=rwc", file.display()),
        data_root: tmp.path().join("data"),
        ..Default::default()
    };
    config.ensure_data_dirs()?;
    if phase == "authority" {
        config.data_root = root.join("data");
    }
    config.storage.postgis_url_file = Some(root.join("reader"));
    config.security.require_session = true;
    let pool = db::connect_pool(&config).await?;
    let app = open(&config).await?;
    if phase == "authority" {
        let path = "/api/spatial/search?bbox=0,0,1,1&layer=rasters&field_id=field-1";
        call(&app, "GET", path, "", Value::Null, 401).await?;
        call(&app, "GET", path, "west", Value::Null, 404).await?;
        let page = call(&app, "GET", path, "east", Value::Null, 200).await?;
        assert_eq!(page["ids"], json!(["scene"]));
        assert_eq!(page["items"][0]["valid_fraction"], json!(0.75));
        assert!(page["items"][0].get("object_key").is_none());
        let empty = call(
            &app,
            "GET",
            &format!("{path}&after=scene"),
            "east",
            Value::Null,
            200,
        )
        .await?;
        assert_eq!(empty["ids"], json!([]));
        let pin = "/api/portal/fields/field-1/observations?latitude=0.75&longitude=0.25";
        let history = call(&app, "GET", pin, "east", Value::Null, 200).await?;
        assert_eq!(history["observations"][0]["product_id"], "scene");
        assert_eq!(history["screening"][0]["source_id"], "hls-v2");
        assert_eq!(history["screening"][0]["signal"]["status"], "insufficient");
        assert_eq!(history["screening"][0]["signal"]["days"], 1);
        assert_eq!(history["observations"][0]["source"], "hls");
        assert!((history["observations"][0]["value"].as_f64().unwrap() - 0.1).abs() < 1e-6);
        call(&app, "GET", pin, "west", Value::Null, 404).await?;
        let series = call(
            &app,
            "GET",
            "/api/fields/field-1/timeseries/summary?metric=sat.ndvi.mean",
            "east",
            Value::Null,
            200,
        )
        .await?;
        assert_eq!(series["observation_count"], 1);
        call(
            &app,
            "GET",
            "/api/catalog/products/scene/tiles/8/128/127.png",
            "east",
            Value::Null,
            200,
        )
        .await?;
        call(
            &app,
            "GET",
            "/api/catalog/products/scene/tiles/8/128/127.png",
            "west",
            Value::Null,
            404,
        )
        .await?;
        return Ok(());
    }
    let moved = "/api/spatial/search?bbox=4,4,5,5&layer=fields";
    let published = "/api/spatial/search?bbox=4,4,5,5&layer=products";
    if phase == "refresh" {
        for (path, id) in [(moved, "field-1"), (published, "new")] {
            let page = call(&app, "GET", path, "east", Value::Null, 200).await?;
            assert_eq!(page["ids"], json!([id]));
        }
        let page = call(
            &app,
            "GET",
            "/api/spatial/search?bbox=0,0,1,1",
            "east",
            Value::Null,
            200,
        )
        .await?;
        assert_eq!(page["ids"], json!(["field-2"]));
        return Ok(());
    }
    assert_eq!(phase, "mutate");
    for (layer, expected) in [
        ("fields", json!(["field-1", "field-2"])),
        ("products", json!(["p"])),
    ] {
        let path = format!("/api/spatial/search?bbox=0,0,1,1&layer={layer}");
        for (token, ids) in [("east", expected), ("west", json!([]))] {
            let page = call(&app, "GET", &path, token, Value::Null, 200).await?;
            assert_eq!(page["ids"], ids);
        }
    }
    sqlx::query("UPDATE fields SET boundary_json=? WHERE field_id='field-1'")
        .bind(json!({"type":"Polygon","coordinates":[[[4,4],[5,4],[5,5],[4,5],[4,4]]]}).to_string())
        .execute(&pool)
        .await?;
    call(&app, "GET", moved, "east", Value::Null, 409).await?;
    call(&app, "GET", moved, "west", Value::Null, 200).await?;
    call(&app, "GET", published, "east", Value::Null, 200).await?;
    sqlx::query("INSERT INTO catalog_products(product_id,level,kind,algorithm_id,algorithm_version,parameters_json,parameters_hash,field_id,crs,bbox_min_x,bbox_min_y,bbox_max_x,bbox_max_y,created_at) VALUES ('new','l2','ndvi','fixture','1','{}','new','field-1','EPSG:4326',4,4,5,5,datetime('now'))").execute(&pool).await?;
    call(&app, "GET", published, "east", Value::Null, 409).await?;
    call(&app, "GET", published, "west", Value::Null, 200).await?;
    geo_hub::backup::backup_database(&config, &changed).await?;
    sqlx::query("UPDATE fields SET owner='west' WHERE field_id='field-1'")
        .execute(&pool)
        .await?;
    for org in ["east", "west"] {
        for path in [moved, published] {
            call(&app, "GET", path, org, Value::Null, 409).await?;
        }
    }
    Ok(())
}
