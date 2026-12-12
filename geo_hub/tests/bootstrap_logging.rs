use std::process::Command;

#[test]
fn first_login_code_stays_out_of_startup_logs() {
    for format in ["text", "json"] {
        let tmp = tempfile::tempdir().unwrap();
        let secret = "private-bootstrap-test-value";
        let output = Command::new(env!("CARGO_BIN_EXE_geo_hub"))
            .current_dir(tmp.path())
            .env_clear()
            .env("RUST_LOG", "info")
            .env("GEO_HUB__DATABASE_URL", "sqlite://test.db?mode=rwc")
            .env("GEO_HUB__DATA_ROOT", tmp.path().join("data"))
            .env("GEO_HUB__BOOTSTRAP__ACCESS_CODE", secret)
            .env("GEO_HUB__BOOTSTRAP__SEED_DEMO", "false")
            .env("GEO_HUB__OBSERVABILITY__LOG_FORMAT", format)
            .arg("seed-demo")
            .output()
            .unwrap();
        assert!(output.status.success(), "{format} bootstrap failed");
        let logs = [output.stdout, output.stderr].concat();
        let logs = String::from_utf8_lossy(&logs);
        assert!(logs.contains("first-run bootstrap"));
        assert!(!logs.contains(secret), "{format} logs exposed the code");
    }
}
