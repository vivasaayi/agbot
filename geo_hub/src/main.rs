use anyhow::{bail, Context};
use geo_hub::config::LogFormat;
use geo_hub::{catalog, db, serve, HubConfig};
use tracing::info;

/// Initialize tracing. `RUST_LOG` controls levels (default `info`); the config
/// selects text (default) or JSON output for log aggregation.
fn init_logging(config: &HubConfig) {
    use tracing_subscriber::{fmt, EnvFilter};
    let filter = EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info"));
    let builder = fmt().with_env_filter(filter);
    match config.observability.log_format {
        LogFormat::Json => builder.json().init(),
        LogFormat::Text => builder.init(),
    }
}

const USAGE: &str = "usage: geo_hub [migrate | seed-demo | catalog zonal <raster.tif> <source> < boundary.json | catalog register <dir> [--farm-id <id>] | sen2cor run <input.SAFE> [output_dir] | backup <dest.db> | restore <src.db>]";

#[derive(Clone, Copy)]
enum Command<'a> {
    Serve,
    Zonal(&'a str, &'a str),
    Migrate,
    SeedDemo,
    Backup(&'a str),
    Restore(&'a str),
    Register(&'a str, Option<&'a str>),
    Sen2Cor(&'a str, Option<&'a str>),
}

fn parse_command<'a>(args: &[&'a str]) -> anyhow::Result<Command<'a>> {
    Ok(match args {
        [] => Command::Serve,
        ["catalog", "zonal", path, source] => Command::Zonal(path, source),
        ["migrate"] => Command::Migrate,
        ["seed-demo"] => Command::SeedDemo,
        ["backup", dest] => Command::Backup(dest),
        ["restore", src] => Command::Restore(src),
        ["catalog", "register", dir] => Command::Register(dir, None),
        ["catalog", "register", dir, "--farm-id", farm] if !farm.trim().is_empty() => {
            Command::Register(dir, Some(farm))
        }
        ["sen2cor", "run", input] => Command::Sen2Cor(input, None),
        ["sen2cor", "run", input, dir] => Command::Sen2Cor(input, Some(dir)),
        _ => bail!("{USAGE}"),
    })
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    // Help and parse failures must never migrate or seed the default database.
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args
        .iter()
        .any(|arg| matches!(arg.as_str(), "-h" | "--help"))
    {
        println!("{USAGE}");
        return Ok(());
    }
    let command = parse_command(&args.iter().map(String::as_str).collect::<Vec<_>>())?;

    if let Command::Zonal(path, source) = command {
        let boundary = std::io::read_to_string(std::io::stdin())?;
        let stats = geo_hub::field_timeseries::field_raster_stats(path, "input", Some(&boundary))?;
        let metrics: std::collections::BTreeMap<_, _> = stats
            .into_iter()
            .map(|(stat, value)| {
                (
                    shared::timeseries_naming::satellite_metric("ndvi", stat),
                    value,
                )
            })
            .collect();
        println!(
            "{}",
            serde_json::json!({"metrics":metrics,"source":geo_hub::field_timeseries::source_family(Some(source))})
        );
        return Ok(());
    }
    // Load configuration (from GEO_HUB_* env vars or geo_hub.{toml}) before
    // logging so the log format can be configured.
    let config = HubConfig::load().context("failed to load hub config")?;
    init_logging(&config);
    config
        .ensure_data_dirs()
        .context("failed to create data directories")?;

    #[cfg(feature = "hosted")]
    if matches!(command, Command::Backup(_) | Command::Restore(_)) {
        bail!("Use PostgreSQL dump and restore for the hosted database");
    }

    // Database file management runs before opening a pool or bootstrapping:
    // restore replaces the database file, and bootstrap would otherwise
    // recreate/seed it first.
    match command {
        Command::Backup(dest) => {
            let path = geo_hub::backup::backup_database(&config, std::path::Path::new(dest))
                .await
                .context("backup failed")?;
            println!("backup written to {}", path.display());
            return Ok(());
        }
        Command::Restore(src) => {
            geo_hub::backup::restore_database(&config, std::path::Path::new(src))
                .await
                .context("restore failed")?;
            println!("restored database from {src}");
            return Ok(());
        }
        _ => {}
    }

    // Connect to database pool
    let pool = db::connect_pool(&config)
        .await
        .context("failed to connect database")?;

    if matches!(command, Command::Migrate) {
        println!(
            "Database schema version {}",
            db::schema_version(&pool).await?
        );
        return Ok(());
    }

    // First-run bootstrap: seed a default org/account/access code on a fresh
    // server so the farmer PWA is usable immediately. No-op once provisioned.
    geo_hub::bootstrap::ensure_bootstrap(&pool, &config.bootstrap)
        .await
        .context("first-run bootstrap failed")?;

    // Subcommands: `geo_hub catalog register <dir>` walks product_record.json
    // sidecars and registers them; no args runs the server.
    match command {
        Command::SeedDemo => {
            geo_hub::bootstrap::seed_demo(&pool, &config.bootstrap.org_id).await?;
            println!("Sample data available: farm-demo / field-demo");
            Ok(())
        }
        Command::Serve => {
            info!(
                bind = %config.bind_address,
                runtime_mode = %config.runtime_mode,
                landsat_source = %config.landsat.source,
                "starting geo_hub"
            );
            serve(config, pool).await
        }
        Command::Register(dir, farm) => {
            let now = chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true);
            let report =
                catalog::register_sidecars_for_farm(&pool, std::path::Path::new(dir), &now, farm)
                    .await
                    .context("failed to register sidecar directory")?;
            println!(
                "registered {} product(s), {} failed",
                report.registered.len(),
                report.failed.len()
            );
            for (path, reason) in &report.failed {
                eprintln!("  FAILED {path}: {reason}");
            }
            if report.failed.is_empty() {
                Ok(())
            } else {
                bail!("{} sidecar(s) failed to register", report.failed.len())
            }
        }
        Command::Sen2Cor(input, output) => {
            let output_dir = output
                .map(std::path::PathBuf::from)
                .unwrap_or_else(|| config.data_root.join("sen2cor"));
            let outcome = geo_hub::sen2cor::run_sen2cor(
                &pool,
                &geo_hub::sen2cor::SystemProcessRunner,
                &geo_hub::sen2cor::Sen2CorConfig::from_env(),
                std::path::Path::new(input),
                &output_dir,
            )
            .await
            .context("sen2cor run failed")?;
            println!(
                "scene {}: L2A at {} — {} band product(s) registered (L0 {})",
                outcome.scene_id,
                outcome.l2a_safe.display(),
                outcome.band_products.len(),
                outcome.l0_product_id,
            );
            Ok(())
        }
        Command::Zonal(_, _) | Command::Migrate | Command::Restore(_) | Command::Backup(_) => {
            unreachable!("handled before bootstrap")
        }
    }
}
