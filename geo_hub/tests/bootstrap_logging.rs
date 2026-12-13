use std::process::Command;

#[test]
fn first_login_code_stays_out_of_startup_logs() {
    for format in ["text", "json"] {
        let tmp = tempfile::tempdir().unwrap();
        let secret = geo_hub::portal_auth::generate_access_code();
        let output = Command::new(env!("CARGO_BIN_EXE_geo_hub"))
            .current_dir(tmp.path())
            .env_clear()
            .env("RUST_LOG", "info")
            .env("GEO_HUB__DATABASE_URL", "sqlite://test.db?mode=rwc")
            .env("GEO_HUB__DATA_ROOT", tmp.path().join("data"))
            .env("GEO_HUB__BOOTSTRAP__ACCESS_CODE", &secret)
            .env("GEO_HUB__BOOTSTRAP__SEED_DEMO", "false")
            .env("GEO_HUB__OBSERVABILITY__LOG_FORMAT", format)
            .arg("seed-demo")
            .output()
            .unwrap();
        assert!(output.status.success(), "{format} bootstrap failed");
        let logs = [output.stdout, output.stderr].concat();
        let logs = String::from_utf8_lossy(&logs);
        assert!(logs.contains("first-run bootstrap"));
        assert!(!logs.contains(&secret), "{format} logs exposed the code");
    }
}

#[test]
fn help_and_invalid_commands_never_open_storage() {
    for (args, success) in [
        (vec!["migrate", "--help"], true),
        (vec!["restore", "-h"], true),
        (vec!["--help"], true),
        (vec!["migrate", "--unknown"], false),
        (vec!["catalog", "register", "tmp", "--farm-id"], false),
        (vec!["restore"], false),
        (vec!["migrat"], false),
    ] {
        let tmp = tempfile::tempdir().unwrap();
        let output = Command::new(env!("CARGO_BIN_EXE_geo_hub"))
            .current_dir(tmp.path())
            .env_clear()
            .env("GEO_HUB__DATABASE_URL", "sqlite://test.db?mode=rwc")
            .env("GEO_HUB__DATA_ROOT", tmp.path().join("data"))
            .args(&args)
            .output()
            .unwrap();
        assert_eq!(
            std::fs::read_dir(tmp.path()).unwrap().count(),
            0,
            "{args:?} modified storage"
        );
        assert_eq!(output.status.success(), success, "{args:?}");
        if success {
            assert!(String::from_utf8_lossy(&output.stdout).contains("migrate"));
        }
    }
}
