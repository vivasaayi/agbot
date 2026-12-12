//! SQLite backup / restore for the geo_hub appliance.
//!
//! Backup uses SQLite's `VACUUM INTO`, which writes a single consistent
//! snapshot file even while the database is in WAL mode and being read — so it
//! is safe to run against a live server. Restore copies a validated snapshot
//! back over the configured database file and refuses stale `-wal` / `-shm`
//! sidecars that would otherwise shadow the restored contents; run it with the
//! server stopped.
//!
//! Both operate on the file-backed `sqlite://` path from [`HubConfig`], so they
//! are no-ops for in-memory or non-sqlite URLs (which error clearly).

use std::io::Read;
use std::path::{Path, PathBuf};

use anyhow::{bail, Context, Result};
use sqlx::sqlite::SqlitePoolOptions;

use crate::config::HubConfig;

/// Leading bytes of every SQLite database file ("SQLite format 3\0").
const SQLITE_MAGIC: &[u8; 16] = b"SQLite format 3\x00";

/// Write a consistent snapshot of the configured database to `dest` using
/// `VACUUM INTO`. Fails if `dest` already exists (backups are never
/// overwritten) or if the database URL is not a file-backed sqlite path.
/// Returns the destination path.
pub async fn backup_database(config: &HubConfig, dest: &Path) -> Result<PathBuf> {
    let source = config
        .database_file_path()
        .context("backup requires a file-backed sqlite database_url")?;
    if !source.exists() {
        bail!("source database {} does not exist", source.display());
    }
    if dest.exists() {
        bail!(
            "backup destination {} already exists; refusing to overwrite",
            dest.display()
        );
    }
    if let Some(parent) = dest.parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent)
                .with_context(|| format!("creating backup directory {}", parent.display()))?;
        }
    }

    // Read-write open (the file exists) so WAL-mode databases attach cleanly;
    // VACUUM INTO does not modify the source.
    let url = format!("sqlite://{}?mode=rw", source.display());
    let pool = SqlitePoolOptions::new()
        .max_connections(1)
        .connect(&url)
        .await
        .with_context(|| format!("opening source database {}", source.display()))?;

    // VACUUM INTO takes a string-literal target, not a bound parameter; escape
    // single quotes in the path defensively.
    let escaped = dest.to_string_lossy().replace('\'', "''");
    let result = sqlx::query(&format!("VACUUM INTO '{escaped}'"))
        .execute(&pool)
        .await
        .context("VACUUM INTO failed");
    pool.close().await;
    result?;

    Ok(dest.to_path_buf())
}

/// Restore only a standalone snapshot, with the server stopped. Keep the
/// original database intact until a same-directory copy passes validation.
pub async fn restore_database(config: &HubConfig, source: &Path) -> Result<()> {
    let target = config
        .database_file_path()
        .context("restore requires a file-backed sqlite database_url")?;
    validate_sqlite_file(source)?;
    let parent = target
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    std::fs::create_dir_all(parent)?;
    if target.exists() && source.canonicalize()? == target.canonicalize()? {
        bail!("restore source and destination must differ");
    }
    check_sidecars(source)?;
    let staged = tempfile::NamedTempFile::new_in(parent)?;
    std::io::copy(&mut std::fs::File::open(source)?, &mut staged.as_file())?;
    staged.as_file().sync_all()?;
    let options = sqlx::sqlite::SqliteConnectOptions::new()
        .filename(staged.path())
        .read_only(true)
        .immutable(true);
    let pool = SqlitePoolOptions::new()
        .max_connections(1)
        .connect_with(options)
        .await?;
    let result = async {
        let check: String = sqlx::query_scalar("PRAGMA integrity_check")
            .fetch_one(&pool)
            .await?;
        if check != "ok" {
            bail!("SQLite integrity check failed: {check}");
        }
        // A valid SQLite database from another application is not a hub snapshot.
        sqlx::query("SELECT field_id, owner FROM fields LIMIT 0")
            .execute(&pool)
            .await?;
        sqlx::query("SELECT product_id, path FROM catalog_products LIMIT 0")
            .execute(&pool)
            .await?;
        Ok::<(), anyhow::Error>(())
    }
    .await;
    pool.close().await;
    result.context("invalid Geo Hub snapshot")?;
    check_sidecars(&target)?;
    staged
        .persist(&target)
        .context("installing verified snapshot")?;
    Ok(())
}

fn check_sidecars(path: &Path) -> Result<()> {
    for suffix in ["-wal", "-shm", "-journal"] {
        let mut sidecar = path.as_os_str().to_owned();
        sidecar.push(suffix);
        if Path::new(&sidecar).try_exists()? {
            bail!(
                "database has a {suffix} sidecar; stop the server and checkpoint before restoring"
            );
        }
    }
    Ok(())
}

/// Confirm `path` exists and begins with the SQLite file magic, so restore
/// refuses a truncated or wrong-type file before clobbering the live database.
fn validate_sqlite_file(path: &Path) -> Result<()> {
    if !path.exists() {
        bail!("backup file {} does not exist", path.display());
    }
    let mut file = std::fs::File::open(path)
        .with_context(|| format!("opening backup file {}", path.display()))?;
    let mut header = [0u8; 16];
    file.read_exact(&mut header)
        .with_context(|| format!("reading header of {}", path.display()))?;
    if &header != SQLITE_MAGIC {
        bail!(
            "{} is not a valid SQLite database (bad header)",
            path.display()
        );
    }
    Ok(())
}
