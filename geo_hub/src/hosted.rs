//! PostgreSQL runtime for a validated appliance migration. Never creates or
//! seeds an empty database when deployment configuration is missing.
use crate::config::HubConfig;
use anyhow::{ensure, Result};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use std::{str::FromStr, time::Duration};

pub type DbPool = sqlx::PgPool;
pub type Backend = sqlx::Postgres;
pub type DbConnection = sqlx::PgConnection;
pub type DbRow = sqlx::postgres::PgRow;

pub async fn connect_pool(_config: &HubConfig) -> Result<DbPool> {
    let path = std::env::var("AGBOT_APPLIANCE_URL_FILE")?;
    let secret = std::fs::read_to_string(path)?;
    let opts = PgConnectOptions::from_str(secret.trim())
        .map_err(|_| anyhow::anyhow!("Invalid appliance connection settings"))?
        .options([("search_path", "pg_catalog,appliance"), ("timezone", "UTC")]);
    let pool = PgPoolOptions::new()
        .max_connections(16)
        .acquire_timeout(Duration::from_secs(5))
        .connect_with(opts)
        .await?;
    schema_version(&pool).await?;
    Ok(pool)
}

pub async fn schema_version(pool: &DbPool) -> Result<i64> {
    let ok:bool = sqlx::query_scalar("SELECT EXISTS(SELECT FROM pg_namespace n JOIN pg_roles r ON r.rolname=current_user WHERE n.nspname='appliance' AND obj_description(n.oid,'pg_namespace') LIKE 'agbot-v6:%' AND NOT r.rolsuper AND NOT r.rolbypassrls AND NOT has_schema_privilege(current_user,n.oid,'CREATE') AND has_table_privilege(current_user,'appliance.fields','SELECT'))").fetch_one(pool).await?;
    ensure!(
        ok,
        "Expected a migrated v6 appliance database and restricted application role"
    );
    Ok(6)
}

/// Dynamic filters are built solely from code-owned fragments. Values are
/// bound separately. Use ordinal bind markers on PostgreSQL.
pub fn parameters(sql: &str) -> String {
    let mut out = String::with_capacity(sql.len());
    let mut quoted = false;
    let mut index = 0;
    for c in sql.chars() {
        if c == '\'' {
            quoted = !quoted;
        }
        if !quoted && c == '?' {
            index += 1;
            out.push('$');
            out.push_str(&index.to_string());
        } else {
            out.push(c);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn placeholders_leave_quoted_values_and_numbered_markers_intact() {
        assert_eq!(
            parameters("SELECT ?, '?', ?, 'don''t?'"),
            "SELECT $1, '?', $2, 'don''t?'"
        );
        assert_eq!(parameters("SELECT $1"), "SELECT $1");
    }
}
