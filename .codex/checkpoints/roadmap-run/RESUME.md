# GIS release
- Run and batch `gis-release`. Baseline `7da378c`. Implementation commit `12f6f07`. One software batch committed. No deployment. Roadmap hash `497e5ae52336faf728e200f65fa8ebaede4b1db0ee1e2829e6d3a4a5ace043f8`.
- Five lanes implemented. Cargo, network raster and simulation acceptance passed. Commands and file groups are in SQLite events.
- Hosted NDVI authority is opt-in. Existing field and legacy product writes remain on SQLite. See docs/ops/raster-authority.md.
- Capture verified backups, test Mac integration and deploy the same revision linux/amd64 via infra to squarebrothers_vps staging only. Production unchanged. Previous `gis-delivery` run still needs calibrated observations and independent field controls per docs/ops/sensor-validation.md.
