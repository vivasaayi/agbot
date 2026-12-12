# Offline GIS recovery

Use a trusted host with Python 3.9 or later, an encrypted backup destination and enough space for both a snapshot and a separate restore. Database-only rollback is covered in [installation](install.md). This procedure covers the SQLite file and explicitly supplied local storage roots. It cannot recover missing remote imagery, secrets or external services.

1. Stop the API, workers and every process writing to the database or artifact roots. Keep them stopped through the snapshot. Run from the service working directory so relative paths resolve the same way. Mount all roots at their service paths. Keep the database outside those roots. Supply each storage directory or individual external file with a unique basename.
2. Use a fresh destination under an existing private directory. Include every referenced raster, report and sensor file. The example assumes a single artifact volume.

```sh
python3 scripts/gis_recovery.py snapshot /opt/agbot/db/geo_hub.db /backup/season-01 /opt/agbot/data
```

3. Record the printed SHA-256 receipt separately in a trusted release or backup record. The snapshot contains private farm data and session records. Restrict access, encrypt it and keep the original volume set for rollback. A hash stored alongside an editable backup cannot attest its origin.
4. On an isolated host, use the independently recorded receipt to verify and extract into a new directory.

```sh
python3 scripts/gis_recovery.py recover /backup/season-01 "$RECEIPT" /restore/season-01
```

5. Map the recovered `hub.db` to the test database path. Mount the recovered roots at the paths recorded in `manifest.json` inside the isolated runtime. Absolute references are preserved. Keep production volumes, live providers, outbound jobs and production credentials disconnected. Invalidate recovered sessions before opening access to users.
6. Verify organization counts, field geometry, observations, reports and uncached raster values against a known control. Compare source IDs and checksums, then record elapsed time, recovery point and discrepancies. On failure keep traffic off the restored service and retain the original pair of volumes. Switching traffic requires separate deployment acceptance.

Snapshot creation checks SQLite integrity, required columns, catalog artifact paths, available SHA-256 values and RGB file references. It rejects symlinks and missing local references. Restore verifies the manifest and every file before publishing. Empty nested directories, metadata permissions and external object stores are outside the copy contract. Stop writers because matching checksums alone cannot prove a consistent point in time across multiple stores.

Run `bash scripts/test recovery` for missing, changed, linked and misplaced artifacts and overwrite refusal. `RUNTIME_MODE=SIMULATION bash scripts/verify-e2e.sh` additionally restores a disposable database, simulated LiDAR files and map outputs. It compares uncached tile bytes and checks the saved scouting note through a new browser session.
