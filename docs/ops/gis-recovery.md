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

## Automated offline backup and drill

Use the maintenance command for the Geo Hub SQLite database and local artifact
volumes. Install Python 3.9+ on the recovery host. Keep backup, receipt and
scratch directories separate, encrypted and owned by the recovery account
with mode 0700. Keep them outside the input roots. Budget one full copy each
in backup and scratch. Configure the service working directory and original
mount paths as in step 1 above.

Run this command from a scheduled offline maintenance job **after stopping
all writers** or against a writable clone of a consistent, quiesced volume
snapshot. The offline flag attests to that condition. The job also takes an
immediate SQLite transaction to exclude another database writer during copy.
The transaction cannot exclude file writes. The command never starts or stops
services.

```sh
umask 077
python3 -B scripts/gis_maintenance.py backup --offline \
  /opt/agbot/db/geo_hub.db /backup/gis /receipts/gis /scratch/gis /opt/agbot/data
```

Each invocation creates a unique candidate, checks the catalog and digests,
restores it to an isolated temporary directory, runs SQLite integrity checks
and compares field, product and time series row counts. It publishes the
bundle only after those checks succeed. A successful exit produces a private
JSON receipt in the records directory and on stdout. Escrow the receipt
independently of the vault, and restrict the scheduler logs. Treat any nonzero
exit or missing receipt as a failure, even if a bundle exists. Preserve the
previous verified pair. No earlier backups are pruned.

To repeat a restore test without access to the source, mount the protected
vault and an independent receipt copy, set `BUNDLE_ID` to the 32-character
bundle value from the trusted record and run the following.

```sh
python3 -B scripts/gis_maintenance.py drill /backup/gis \
  "/receipts/gis/$BUNDLE_ID.json" /scratch/gis
```

The drill removes its temporary copy automatically. For interactive recovery
use step 4 above with `/backup/gis/$BUNDLE_ID` and the receipt's `sha256`.
The restore duration measures local verification and extraction only. Record
full service recovery time separately. Schedule drills from an independent
backup copy and alert on failed runs or an overdue snapshot according to
the approved recovery targets. This tool does not install a schedule,
configure off-site replication, back up PostGIS or copy remote object stores.

## VPS staging runtime check

On the staging host, supply the full image ID, exact source revision and
platform from the trusted build record. Use an account authorized for Docker
inspection. Do not expose the Docker socket to Geo Hub.

```sh
python3 -B scripts/gis_maintenance.py staging "$IMAGE_ID" "$SOURCE_REVISION" "$PLATFORM"
```

This read-only check expects one healthy VPS staging app, the matching
immutable image, revision label and platform, a loopback-only published port,
the two dedicated Compose volumes, required sessions and demo seeding off.
It rejects the Mac integration project even though its legacy name includes
staging. It outputs only the runtime identity and timestamp. Record the
reviewer and result alongside the restricted release evidence. Separately
verify ingress and denial tests, credential isolation, persistence across
restart, browser flows and recovery. A passing local fixture does not attest
to the VPS state.

Run `python3 -B scripts/test-gis-maintenance.py` for independent drill,
tamper, WAL writer exclusion and staging configuration checks.
