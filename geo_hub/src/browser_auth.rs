//! Browser sessions and Google account linking for existing portal accounts.

use axum::{
    extract::{Query, State},
    http::{header, HeaderMap, HeaderValue},
    response::{IntoResponse, Redirect, Response},
    Json,
};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use chrono::Utc;
use reqwest::Url;
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::time::Duration;

use crate::{
    error::{AppError, AppResult},
    portal_auth::{generate_session_token, hash_token, SESSION_TTL_DAYS},
    routes::portal::{
        bearer_token, create_portal_session, resolve_portal_session, try_portal_login,
        PortalIdentity, PortalLoginRequest,
    },
    state::AppState,
};

const SESSION_COOKIE: &str = "__Host-atlas_session";
const FLOW_COOKIE: &str = "__Host-atlas_google_flow";
const FLOW_TTL: i64 = 600;
const GOOGLE_CALLBACK: &str = "/api/portal/google/callback";
const MAP_RETURN: &str = "/?auth=complete";
const SIGN_IN_FAILED: &str = "/portal/?auth=failed";

fn origin(state: &AppState) -> Option<&str> {
    let configured = state.config.security.browser_origin.as_deref()?;
    let url = Url::parse(configured).ok()?;
    (url.scheme() == "https" && url.origin().ascii_serialization() == configured)
        .then_some(configured)
}

pub(crate) fn same_origin(state: &AppState, headers: &HeaderMap) -> bool {
    origin(state).is_some_and(|origin| {
        headers
            .get(header::ORIGIN)
            .and_then(|value| value.to_str().ok())
            == Some(origin)
    })
}

fn read_cookie<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    headers
        .get_all(header::COOKIE)
        .iter()
        .filter_map(|value| value.to_str().ok())
        .flat_map(|value| value.split(';'))
        .filter_map(|pair| pair.trim().split_once('='))
        .find_map(|(key, value)| (key == name && !value.is_empty()).then_some(value))
}

pub(crate) fn browser_session(headers: &HeaderMap) -> Option<&str> {
    read_cookie(headers, SESSION_COOKIE)
}

pub(crate) fn session_token(headers: &HeaderMap) -> Option<&str> {
    browser_session(headers).or_else(|| bearer_token(headers))
}

fn cookie(name: &str, value: &str, max_age: i64) -> HeaderValue {
    HeaderValue::from_str(&format!(
        "{name}={value}; Path=/; Max-Age={max_age}; Secure; HttpOnly; SameSite=Lax"
    ))
    .expect("generated cookies use only ASCII")
}

fn session_cookie(token: &str) -> HeaderValue {
    cookie(SESSION_COOKIE, token, SESSION_TTL_DAYS * 86400)
}

pub(crate) fn clear_session_cookie() -> HeaderValue {
    cookie(SESSION_COOKIE, "", 0)
}

struct GoogleConfig<'a> {
    client: &'a str,
    secret: &'a str,
    callback: String,
}

impl<'a> GoogleConfig<'a> {
    fn get(state: &'a AppState) -> Option<Self> {
        let security = &state.config.security;
        let client = security
            .google_client_id
            .as_deref()
            .filter(|id| !id.is_empty())?;
        let secret = security
            .google_client_secret
            .as_deref()
            .filter(|secret| !secret.is_empty())?;
        Some(Self {
            client,
            secret,
            callback: format!("{}{GOOGLE_CALLBACK}", origin(state)?),
        })
    }
}

pub(crate) async fn browser_config(State(state): State<AppState>) -> impl IntoResponse {
    (
        [(header::CACHE_CONTROL, "no-store")],
        Json(serde_json::json!({
            "cookie_login": origin(&state).is_some(),
            "google": GoogleConfig::get(&state).is_some()
        })),
    )
}

pub(crate) async fn browser_login(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(request): Json<PortalLoginRequest>,
) -> AppResult<impl IntoResponse> {
    if !same_origin(&state, &headers) {
        return Err(AppError::Forbidden(
            "browser request must be same-origin".into(),
        ));
    }
    let Some(session) = try_portal_login(&state, &request.access_code).await else {
        tokio::time::sleep(Duration::from_millis(250)).await;
        return Err(AppError::Unauthorized);
    };
    Ok((
        [
            (header::SET_COOKIE, session_cookie(&session.token)),
            (header::CACHE_CONTROL, HeaderValue::from_static("no-store")),
        ],
        Json(serde_json::json!({
            "account_id": session.account_id,
            "org_id": session.org_id,
            "party_type": session.party_type,
            "expires_at": session.expires_at
        })),
    ))
}

#[derive(Deserialize)]
pub(crate) struct GoogleStart {
    return_to: Option<String>,
}

pub(crate) async fn google_start(
    State(state): State<AppState>,
    Query(query): Query<GoogleStart>,
) -> AppResult<Response> {
    let path = match query.return_to.as_deref() {
        Some("/") | Some("/app") => MAP_RETURN,
        _ => "/portal/",
    };
    start_flow(&state, None, path).await
}

pub(crate) async fn google_link(
    State(state): State<AppState>,
    headers: HeaderMap,
) -> AppResult<Response> {
    let token = browser_session(&headers).ok_or(AppError::Unauthorized)?;
    let identity = resolve_portal_session(&state, token).await?;
    start_flow(&state, Some(&identity.session_id), "/portal/?auth=linked").await
}

async fn start_flow(
    state: &AppState,
    link_session_id: Option<&str>,
    return_path: &str,
) -> AppResult<Response> {
    let config = GoogleConfig::get(state).ok_or(AppError::NotFound)?;
    let flow_state = generate_session_token();
    let verifier = generate_session_token();
    let now = Utc::now().timestamp();
    sqlx::query("DELETE FROM portal_google_flows WHERE expires_at <= $1")
        .bind(now)
        .execute(&state.pool)
        .await
        .map_err(anyhow::Error::from)?;
    sqlx::query(
        "INSERT INTO portal_google_flows
         (state_hash, verifier_hash, link_session_id, return_path, expires_at)
         VALUES ($1, $2, $3, $4, $5)",
    )
    .bind(hash_token(&flow_state))
    .bind(hash_token(&verifier))
    .bind(link_session_id)
    .bind(return_path)
    .bind(now + FLOW_TTL)
    .execute(&state.pool)
    .await
    .map_err(anyhow::Error::from)?;

    let challenge = URL_SAFE_NO_PAD.encode(Sha256::digest(verifier.as_bytes()));
    let mut url = Url::parse("https://accounts.google.com/o/oauth2/v2/auth")
        .expect("static Google authorization URL");
    url.query_pairs_mut()
        .append_pair("client_id", config.client)
        .append_pair("redirect_uri", &config.callback)
        .append_pair("response_type", "code")
        .append_pair("scope", "openid")
        .append_pair("state", &flow_state)
        .append_pair("code_challenge", &challenge)
        .append_pair("code_challenge_method", "S256")
        .append_pair("prompt", "select_account");
    Ok(redirect(
        url.as_str(),
        cookie(FLOW_COOKIE, &verifier, FLOW_TTL),
    ))
}

fn redirect(path: &str, cookie: HeaderValue) -> Response {
    (
        [
            (header::SET_COOKIE, cookie),
            (header::CACHE_CONTROL, HeaderValue::from_static("no-store")),
            (
                header::REFERRER_POLICY,
                HeaderValue::from_static("no-referrer"),
            ),
        ],
        Redirect::to(path),
    )
        .into_response()
}

#[derive(Deserialize)]
pub(crate) struct GoogleCallback {
    state: Option<String>,
    code: Option<String>,
}

pub(crate) async fn google_callback(
    State(state): State<AppState>,
    headers: HeaderMap,
    Query(query): Query<GoogleCallback>,
) -> Response {
    let mut failure_path = SIGN_IN_FAILED;
    let result = resolve_callback(&state, &headers, query, &mut failure_path).await;
    let (path, session) = result.unwrap_or_else(|error| {
        if matches!(error, AppError::Anyhow(_)) {
            tracing::warn!("Google sign-in failed while contacting Google or storing the session");
        }
        (failure_path.into(), None)
    });
    let mut response = redirect(&path, cookie(FLOW_COOKIE, "", 0));
    if let Some(token) = session {
        response
            .headers_mut()
            .append(header::SET_COOKIE, session_cookie(&token));
    }
    response
}

async fn resolve_callback(
    state: &AppState,
    headers: &HeaderMap,
    query: GoogleCallback,
    failure_path: &mut &'static str,
) -> AppResult<(String, Option<String>)> {
    let config = GoogleConfig::get(state).ok_or(AppError::NotFound)?;
    let verifier = read_cookie(headers, FLOW_COOKIE).ok_or(AppError::Unauthorized)?;
    let flow_state = query.state.ok_or(AppError::Unauthorized)?;
    // Drain RETURNING to completion before another request can redeem the state.
    let (link_session, path): (Option<String>, String) = sqlx::query_as(
        "DELETE FROM portal_google_flows
         WHERE state_hash = $1 AND verifier_hash = $2 AND expires_at > $3
         RETURNING link_session_id, return_path",
    )
    .bind(hash_token(&flow_state))
    .bind(hash_token(verifier))
    .bind(Utc::now().timestamp())
    .fetch_all(&state.pool)
    .await
    .map_err(anyhow::Error::from)?
    .into_iter()
    .next()
    .ok_or(AppError::Unauthorized)?;
    if path == MAP_RETURN {
        *failure_path = "/portal/?auth=failed&return_to=%2F";
    }
    let code = query.code.ok_or(AppError::Unauthorized)?;
    let link_identity = if let Some(session_id) = link_session {
        let token = browser_session(headers).ok_or(AppError::Unauthorized)?;
        let identity = resolve_portal_session(state, token).await?;
        if identity.session_id != session_id {
            return Err(AppError::Unauthorized);
        }
        Some(identity)
    } else {
        None
    };
    let subject = google_subject(config, &code, verifier).await?;
    complete_identity(state, &subject, link_identity, path).await
}

async fn complete_identity(
    state: &AppState,
    subject: &str,
    link_identity: Option<PortalIdentity>,
    path: String,
) -> AppResult<(String, Option<String>)> {
    if let Some(identity) = &link_identity {
        sqlx::query(
            "INSERT INTO portal_google_identities (subject, account_id)
             SELECT $1, a.account_id
             FROM marketplace_accounts a
             JOIN portal_sessions s ON s.account_id = a.account_id
             WHERE s.session_id = $2 AND s.revoked_at IS NULL AND s.expires_at > $3
               AND a.status = 'active' ON CONFLICT DO NOTHING",
        )
        .bind(subject)
        .bind(&identity.session_id)
        .bind(Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true))
        .execute(&state.pool)
        .await
        .map_err(anyhow::Error::from)?;
    }

    let (account, org, party_type): (String, String, String) = sqlx::query_as(
        "SELECT a.account_id, a.org_id, a.party_type
         FROM portal_google_identities g
         JOIN marketplace_accounts a ON a.account_id = g.account_id
         WHERE g.subject = $1 AND a.status = 'active'",
    )
    .bind(subject)
    .fetch_optional(&state.pool)
    .await
    .map_err(anyhow::Error::from)?
    .ok_or(AppError::Unauthorized)?;

    if let Some(identity) = link_identity {
        if account != identity.account_id {
            return Err(AppError::Unauthorized);
        }
        return Ok((path, None));
    }

    let session = create_portal_session(state, account, org, party_type).await?;
    Ok((path, Some(session.token)))
}

#[derive(Deserialize)]
struct GoogleToken {
    access_token: String,
}

#[derive(Deserialize)]
struct GoogleUser {
    sub: String,
}

async fn google_subject(config: GoogleConfig<'_>, code: &str, verifier: &str) -> AppResult<String> {
    // Read the stable subject from Google's authenticated UserInfo endpoint.
    // The provider token stays on the server and is discarded after this call.
    let client = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(10))
        .build()
        .map_err(anyhow::Error::from)?;
    let token = client
        .post("https://oauth2.googleapis.com/token")
        .form(&[
            ("grant_type", "authorization_code"),
            ("client_id", config.client),
            ("client_secret", config.secret),
            ("redirect_uri", &config.callback),
            ("code", code),
            ("code_verifier", verifier),
        ])
        .send()
        .await
        .map_err(anyhow::Error::from)?
        .error_for_status()
        .map_err(anyhow::Error::from)?
        .json::<GoogleToken>()
        .await
        .map_err(anyhow::Error::from)?;
    let user = client
        .get("https://openidconnect.googleapis.com/v1/userinfo")
        .bearer_auth(token.access_token)
        .send()
        .await
        .map_err(anyhow::Error::from)?
        .error_for_status()
        .map_err(anyhow::Error::from)?
        .json::<GoogleUser>()
        .await
        .map_err(anyhow::Error::from)?;
    if user.sub.is_empty() {
        return Err(AppError::Unauthorized);
    }
    Ok(user.sub)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{db, HubConfig};
    use std::sync::Arc;

    #[tokio::test]
    async fn google_subject_can_only_sign_in_to_its_linked_active_account() -> anyhow::Result<()> {
        let tmp = tempfile::tempdir()?;
        let config = HubConfig {
            database_url: format!("sqlite://{}?mode=rwc", tmp.path().join("hub.db").display()),
            data_root: tmp.path().join("data"),
            ..HubConfig::default()
        };
        config.ensure_data_dirs()?;
        let pool = db::connect_pool(&config).await?;
        let current_version = db::schema_version(&pool).await?;
        sqlx::query("DROP TABLE portal_google_identities; DROP TABLE portal_google_flows; PRAGMA user_version = 1;")
            .execute(&pool)
            .await?;
        for account in ["alice", "bob"] {
            sqlx::query(
                "INSERT INTO marketplace_accounts
                 (account_id, org_id, party_type, role_refs_json, status, created_at, updated_at)
                 VALUES (?1, ?1, 'farmer', '[]', 'active', '', '')",
            )
            .bind(account)
            .execute(&pool)
            .await?;
        }
        pool.close().await;
        let state = AppState {
            pool: db::connect_pool(&config).await?,
            config: Arc::new(config),
            scene_search_cache: Default::default(),
        };
        assert_eq!(db::schema_version(&state.pool).await?, current_version);
        let path = "/portal/".to_string();
        assert!(matches!(
            complete_identity(&state, "google-alice", None, path.clone()).await,
            Err(AppError::Unauthorized)
        ));

        let alice =
            create_portal_session(&state, "alice".into(), "alice".into(), "farmer".into()).await?;
        let alice = resolve_portal_session(&state, &alice.token).await?;
        let (_, token) =
            complete_identity(&state, "google-alice", Some(alice), path.clone()).await?;
        assert!(token.is_none());

        let bob =
            create_portal_session(&state, "bob".into(), "bob".into(), "farmer".into()).await?;
        let bob = resolve_portal_session(&state, &bob.token).await?;
        assert!(matches!(
            complete_identity(&state, "google-alice", Some(bob), path.clone()).await,
            Err(AppError::Unauthorized)
        ));
        let (_, token) = complete_identity(&state, "google-alice", None, path.clone()).await?;
        let identity = resolve_portal_session(&state, &token.expect("Atlas session")).await?;
        assert_eq!(identity.account_id, "alice");
        assert_eq!(identity.org_id, "alice");

        sqlx::query(
            "UPDATE marketplace_accounts SET status = 'inactive' WHERE account_id = 'alice'",
        )
        .execute(&state.pool)
        .await?;
        assert!(matches!(
            complete_identity(&state, "google-alice", None, path).await,
            Err(AppError::Unauthorized)
        ));
        Ok(())
    }
}
