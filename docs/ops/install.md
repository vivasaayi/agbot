# Installing & operating AGBot

AGBot ships as one release artifact — the **geo_hub appliance image** — plus an
`agbot` CLI that runs it on a server and builds the native desktop apps on a Mac.

- **Linux or macOS with Docker:** hosts the geo_hub appliance = farmer portal (web)
  + web workspace/browse + APIs + satellite ingestion. No GUI.
- **Mac (ARM/Intel):** builds and runs the native desktop GUIs (`geo_viewer`,
  `flight_sim_cpp` viewer), pointed at the server over the network.
- **Any device (iPad / Android / desktop):** open the server URL and install the
  farmer PWA from the browser.

## Downloadable farmer launcher

The release workflow packages `agbot-<version>.tar.gz` and a `.sha256` checksum.
Extract the bundle, start Docker, then open **Start AGBot.command** on an Intel
Mac or run `./start.sh` on Linux x86-64. The bundle needs neither Git nor Rust.
It follows its recorded release channel and retains data in named Docker volumes.

These launchers still require a published appliance image. On 2026-09-22 the
stable `:latest` manifest was absent and `:edge` pointed to an older amd64 image;
the changes described here have not been published. Native ARM64/Apple Silicon
and Windows installation remain unverified. See the
[farmer release gate](../reviews/farmer-day-zero-readiness.md).

The bundle uses Compose project name `agbot`. Existing repository installations
may use a different project/volume name. Keep using the existing installation
until its database **and data volume** are migrated and verified; extracting a
bundle does not migrate existing data automatically.

## One-line install

```sh
curl -fsSL https://raw.githubusercontent.com/vivasaayi/agbot/main/scripts/install.sh | sh
```

This clones the repo into `~/.agbot/repo` and links `agbot` onto your PATH.
Overrides: `AGBOT_HOME`, `AGBOT_REPO`, `AGBOT_REF`, `BIN_DIR`.

## Farmer app (Linux or macOS)

Requires Git and Docker with the Compose plugin (Docker Desktop on macOS).
Start Docker before running `agbot up`. A Rust compiler is not needed for the
farmer portal.

```sh
agbot up                 # pull the channel image by digest and start it
open http://127.0.0.1:8080/portal   # farmer PWA
agbot access-code         # show the first-login code again

agbot status             # container + /health status
agbot logs               # follow logs
agbot upgrade            # re-pull, health-check, and roll back on failure
agbot down               # stop (named volumes retained)
```

On first startup, the CLI generates a private sign-in code and saves it in
`~/.agbot/bootstrap-access-code` with owner-only permissions. Sign in with the
code shown by `agbot up`, then choose **Add field**. Draw the boundary or import
a GeoJSON polygon, enter your crop and season, and save. Landsat vegetation
monitoring is enabled by default; initial results depend on provider access and
usable imagery. The app starts without a sample farm.

The code only provisions a **new database**. Existing accounts retain their
original code; changing the file does not reset an account. Keep this file with
your backup. Set `AGBOT_HOME` if you use a different installation directory.

The app listens on `127.0.0.1` by default, so it is accessible from this computer
only. Remote/phone access needs an explicit network deployment; see the security
and TLS sections below. Do not infer multi-tenant isolation from the login gate.
`AGBOT_BIND_ADDRESS` overrides the host interface when configuring such a deployment.

State is persisted in two named Docker volumes across restarts and upgrades:

- `geo_hub_db`   → `/opt/agbot/db`   (SQLite database)
- `geo_hub_data` → `/opt/agbot/data` (ingested scenes / products)

### Disk retention

The pipeline regenerates monthly composites, climatologies, and phenology
products, superseding the prior version each time. By default the appliance
deletes a superseded product's artifact file as it is superseded
(`GEO_HUB__STORAGE__DELETE_SUPERSEDED_ARTIFACTS=true`) so rasters don't
accumulate unbounded on the data volume. Deletion is safety-guarded — only
files under the data root that no other product still references are removed.
Set `AGBOT_DELETE_SUPERSEDED=false` to keep every superseded artifact.

### Backup & restore

A database snapshot does not include imagery or report files. Back up the
`geo_hub_data` volume as well for a complete restoration.

The `geo_hub` binary can snapshot and restore its SQLite database. Backup uses
`VACUUM INTO`, so it is a consistent snapshot safe to take while the server
runs; restore replaces the live file and should be done with the server stopped.

```sh
# Direct Compose commands need the saved bootstrap setting:
export AGBOT_BOOTSTRAP_ACCESS_CODE="$(agbot access-code)"

# Snapshot into the mounted db volume (safe while running):
docker compose -f docker-compose.prod.yml exec geo_hub \
  geo_hub backup /opt/agbot/db/backup-$(date +%F).db

# Restore from a snapshot (stop first, then start again):
agbot down
docker compose -f docker-compose.prod.yml run --rm geo_hub \
  geo_hub restore /opt/agbot/db/backup-2026-07-10.db
agbot up
```

Backup refuses to overwrite an existing destination. Restore stages a copy
next to the target, checks SQLite integrity and required Geo Hub columns, and
atomically replaces the database. It refuses WAL, SHM or journal sidecars on
either file. Stop all writers and complete SQLite checkpointing and clean
shutdown before retrying. Preserve sidecars with the original database.
Allow free space for the staged copy.

For recovery of both the database and imagery see the
[offline GIS recovery procedure](gis-recovery.md).

### Release channels

| Channel  | Image tag | Source                                        |
| -------- | --------- | --------------------------------------------- |
| `stable` | `:latest` | semver releases (tag push / workflow_dispatch)|
| `edge`   | `:edge`   | dated pre-release on every merge to `main`    |

```sh
agbot channel edge       # follow pre-releases
agbot upgrade --channel stable   # one-off upgrade on a specific channel
```

The image ref and port are configurable. `agbot up` and `agbot upgrade` resolve
the selected mutable channel tag to an immutable digest before starting Compose;
an upgrade waits for `/health` and restores the prior running image if the new
one does not become healthy.

```sh
agbot config                          # show current settings
agbot config set port 9090            # expose on a different host port
agbot config set image_repo ghcr.io/<org>/geo-hub
```

### Admin access-code API (security)

The routes that mint, list, and revoke portal access codes
(`/api/admin/portal/access-codes*`) can forge a session for any account, so
they are gated by a static bearer token.

- **Disabled by default.** With no token configured the admin API returns
  `403 Forbidden` — fail-closed. First-run portal login is unaffected: the
  bootstrap access code is seeded directly into the database.
- **Enable it** by setting a strong random token before issuing codes to real
  users:

  ```sh
  export AGBOT_ADMIN_TOKEN="$(openssl rand -hex 32)"
  agbot up          # compose passes it through as GEO_HUB__SECURITY__ADMIN_TOKEN
  ```

  Then call the admin API with `Authorization: Bearer <token>`. A missing or
  wrong token is `401 Unauthorized`.

Treat the token as a secret (it is not baked into the image). Until a full
operator-auth layer lands, keep the server behind a private network or a
TLS-terminating reverse proxy.

To keep the token out of the compose file and the process environment, point it
at a reference instead of an inline value — resolved once at startup:

- `file:/run/secrets/admin_token` (a Docker/systemd secret mount; a bare
  `/run/secrets/...` path is also treated as a file),
- `env:ADMIN_TOKEN` (read from another environment variable).

```sh
# Docker secret mount, resolved via file: reference:
export AGBOT_ADMIN_TOKEN=file:/run/secrets/admin_token
```

A missing file or unset variable fails startup loudly rather than silently
disabling the gate.

### Require a session on the API

The appliance requires a valid portal session on `/api/*` by default. For an
isolated, trusted-LAN development deployment only, it may be explicitly
disabled:

```sh
export AGBOT_REQUIRE_SESSION=false  # GEO_HUB__SECURITY__REQUIRE_SESSION
agbot up
```

Anonymous calls then get `401 Unauthorized`. Health checks, the access-code
login endpoint, the static app shell / PWA / browse assets, public share links,
and the admin API (which uses its own token) stay reachable. Note: Leaflet
raster-tile requests do not send an Authorization header, so map tiles under
`/api/**/tiles/**` require the session too — front the browse/workspace UIs with
an authenticating proxy if you enable the gate. Request bodies are capped at
64 MiB (`GEO_HUB__SECURITY__MAX_BODY_BYTES`).

### Rate limiting

A coarse per-client-IP cap of 120 requests per minute is enabled by default to
blunt login brute-force and runaway clients. Override it only when the network
boundary provides an equivalent control:

```sh
export AGBOT_RATE_LIMIT_PER_MIN=120   # GEO_HUB__SECURITY__RATE_LIMIT_PER_MIN
agbot up
```

`0` disables it. Over the cap → `429 Too Many Requests` with
`Retry-After`. It buckets by the peer IP, so put the reverse proxy in
`X-Forwarded-For`-preserving mode and terminate it close to the app; for
anything finer than a single 60-second fixed window, rate-limit at the proxy.

### TLS via a reverse proxy

geo_hub serves plain HTTP and does not terminate TLS itself. In any exposed
deployment, front it with a TLS-terminating reverse proxy (Caddy, nginx,
Traefik) that:

- terminates HTTPS and proxies to `http://127.0.0.1:8080`,
- forwards the real client IP (`X-Forwarded-For`) so rate-limit buckets and
  logs are meaningful,
- optionally adds its own auth in front of the browse/workspace tile URLs that
  the in-app session gate cannot cover (see the tile caveat above).

Example Caddyfile:

```
agbot.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

### Logging

The appliance emits **structured JSON logs** by default
(`GEO_HUB__OBSERVABILITY__LOG_FORMAT=json`) — one JSON object per record, ready
for a log aggregator. `RUST_LOG` sets levels (default `info`) in either format.
For human-readable local runs set `AGBOT_LOG_FORMAT=text`.

### Health & readiness probes

Two endpoints, both public:

- `GET /health` — **liveness**: the process is up. Dependency-free, so it never
  flaps on a transient database hiccup. The container healthcheck uses this.
- `GET /ready` (alias `GET /readyz`) — **readiness**: returns `200 ready` only
  when the SQLite pool answers a query, else `503`. Point an orchestrator's
  readiness/traffic-gate at this so requests aren't routed before the database
  is reachable.
- `GET /metrics` — **Prometheus metrics**: process liveness (`geo_hub_up`) and
  pipeline queue depth by status (`geo_hub_pipeline_jobs{status="…"}`), so
  alerting can watch a growing `dead`/`failed` count or `queued` backlog. Low
  sensitivity, but scrape it over the private network (or the reverse proxy),
  not the public internet.

## Mac role (desktop GUIs)

Requires `just`, a Rust toolchain, and (for the sim) a C++/CMake toolchain.
Point the CLI at your server, then build+run locally:

```sh
agbot config set geo_hub_url http://<server-host>:8080
agbot viewer             # builds geo_viewer (release, self-contained) and runs it
agbot sim                # builds flight_sim_cpp and runs it headless with defaults
```

`agbot viewer` exports `GEO_HUB_URL` so the Bevy client connects to the server.
The desktop apps are **built locally on the Macs** — they are intentionally not
shipped through CI (which is Linux-only).

## The release loop

1. Merge to `main` → GitHub Actions passes Rust, dependency-security, GIS, C++
   simulator, ARM, appliance vulnerability-scan, and smoke gates, then signs
   and publishes the geo_hub image plus SBOM and build provenance as a **dated
   pre-release** (`vYYYY.MM.DD-<sha>`, `:edge`).
2. Promote with a semver tag (`git tag v1.2.3 && git push --tags`) or a manual
   `workflow_dispatch` → `:latest` + a full GitHub release.
3. On the server, `agbot upgrade` resolves the new channel to its image digest,
   waits for health, and rolls back automatically if the new appliance fails;
   named data volumes are preserved.
4. On a Mac, `agbot viewer` / `agbot sim` build the native apps against the
   server.
