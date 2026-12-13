# GIS delivery

- Run `gis-delivery`, batch `gis-priorities` blocked on field evidence. No completed batch in this run. Implementation commit `390e6b7` on baseline `7ba30a7`. No production changes.
- Roadmap hash `497e5ae52336faf728e200f65fa8ebaede4b1db0ee1e2829e6d3a4a5ace043f8`. Previous farmer checkpoint available at `git show 7ba30a7:.codex/checkpoints/roadmap-run/RESUME.md`.
- Fourteen software checks passed and the corresponding changes were committed, including worker crash recovery, atomic application writes, bounded cache recovery and the 100,000-row concurrent history check. See SQLite events for file inventory, commands and results, and docs/ops/gis-runtime.md to reproduce. PostGIS is a read model with conditional sync, schema 5 tenant revision checks and no installed scheduler. Workers are single host.
- Physical accuracy remains unverified. Schema 6 drone replay ledger, public raw file integrity, backup and synthetic controls passed.
- Obtain calibrated co-registered red/NIR, calibration records, paired same-grid history for at least three UTC dates, independent timestamped geolocated NDVI controls and preregistered limits. Follow docs/ops/sensor-validation.md and run python3 -B scripts/sensor_validation.py /private/evidence/run.json. Low disk, reuse existing target/debug/geo_hub.
