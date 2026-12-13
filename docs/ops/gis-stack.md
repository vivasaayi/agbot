# Staging GIS storage and processing

Use the worker Dockerfile in deploy/gis from a reviewed revision. The
AMD64 worker and the PostGIS and RustFS images must pass disposable
integration before applying the infra staging playbook. Use the same
worker image ID in both environments. The staged activation is additive.
The bootstrap steps below apply only before the first hosted cutover.
For an existing hosted deployment keep the writer in PostgreSQL. Never
rerun the SQLite import or bring the legacy projection service back online.

## First installation

1. Take and restore-test paired database and data backups. Use a closed
   Geo Hub v6 snapshot, owned by one organization, on the trusted Mac.
2. Run `python3 scripts/gis_stack.py SNAPSHOT PRIVATE` once. The directory
   must be new and outside source control. Place a copy of the closed
   database there as snapshot.db. Protect the parent directory with mode
   0700. Only read-only container mounts require subordinate UID access.
3. Build with `docker buildx build --load --platform linux/amd64 --build-arg
   AGRODRONE_COMMIT=$(git rev-parse HEAD) -f deploy/gis/Dockerfile -t
   agbot-worker:$(git rev-parse HEAD) .` from the project root.
4. For integration, use a private Compose directory containing compose.yaml,
   bootstrap.sh, start.sh, import.sh, scripts/raster_authority.sql and
   the private files. Export GIS_PRIVATE as that absolute directory,
   GIS_APP_PROJECT as the isolated appliance project, COMPOSE_PROJECT_NAME
   as its separate GIS project, GIS_WORKER as the tested image ID. Run
   `sh start.sh` there. Verify the database role, the expected ready
   inventory and tenant-authorized searches. Never reuse a volume, secret,
   or database lineage between environments.
5. For the VPS load the immutable worker into the rootless daemon and
   run the infrastructure playbook apps/agbot/gis-staging.yml with
   gis_image, gis_revision and gis_private. Review check mode first.
   Activation uses the next staging-only apps/agbot/deploy.yml run.
   Confirm the authenticated response with scripts/check-gis-stack.py
   through a loopback SSH tunnel. Run verify-host.yml.
6. Exercise scripts/staging_recovery.py backup before declaring recovery
   readiness. Follow staging-recovery.md for key custody and an isolated
   drill. Scheduling is separate.

The database only listens on a local socket with SCRAM authentication.
Object access uses private TLS, tenant-specific IAM, pinned object versions
and SSE-S3. Renew the TLS pair before 365 days. Versioning on a single VPS
does not provide independent redundancy. Two leased workers share this
host. Disk, runtime and host outages can affect both workers.

Treat a changed source snapshot as a new migration. Never overwrite a
serving schema to retry a failed check. An app rollback cannot reverse
writes. Retain the original image, configuration, and verified restore
set for each environment. Before a hosted write cutover, quiesce writers
and prove row parity at the point of transition.

## Hosted operation

Build the app with GIS_FEATURES=hosted and the worker at the same revision.
Exercise both against a restored staging copy before deployment. For the
first transition, provide the verified pre-cutover generation ID as
gis_recovery_id and the private directory and worker image as gis_private
and gis_image to the staging deploy playbook. Review check mode first.
The playbook stops the legacy writer and runs deploy/gis/cutover.sh.
The script retains the previous schema for inspection. After new writes,
recover from a verified hosted dump, never from the retained snapshot.

Integration uses compose.yaml, compose.mac.yaml and compose.hosted.yaml
in order. Staging omits the Mac override. Keep the active and hosted
profiles enabled. Verify two workers, the publisher, PostGIS and RustFS
are healthy. Check that the app has the read-only connection files and
socket and no SQLite volume. Verify authenticated searches after restart.
Run the hosted backup and restore drill described in staging-recovery.md.
