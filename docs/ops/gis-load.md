# GIS mixed-load benchmark

Run from the repository root with Python 3.9+ and a local Docker Unix socket.
Use a trusted, locally built appliance image. Allow at least 3 GiB temporary
disk space and 8 GiB of Docker memory. The PostGIS rehearsal image requires
Linux AMD64 support, including emulation on Apple Silicon.

```sh
python3 -B scripts/test-gis-load.py
python3 -B scripts/gis_load.py agbot:4c375dfdcd9050b14bf33e4e1fed8eccb5941093
```

The driver accepts an image and an optional positive `--cycles` count.
It has no deployment URL or shared database option. It uses a new network,
anonymous volumes, random loopback ports, disposable credentials and synthetic
data. The service runs with a read-only root filesystem, a four-CPU quota and
4 GiB memory limit. Session authentication is enabled. The per-IP rate limit
and pipeline scheduler are disabled only in this fixture so all simulated users
can share the client machine. The driver loads the field projection using the
normal projection importer and a dedicated, restricted PostGIS reader login.

## Test contract

- 16 organizations share the same map extent. Each owns 64 different fields.
  The 1,024 fields have 1,048,576 NDVI observations across four sources and
  256 timestamps four days apart.
- 32 concurrent authenticated clients run 512 cycles apiece with no think time.
  Each cycle reads four 128-point time windows, requests two spatial searches,
  records one scouting visit and requests a different tenant's field once.
  Callers must receive the exact owned field IDs, history timestamps, source
  order and continuation cursor. Foreign fields must return HTTP 404.
- Check all 16,384 unique scouting visits in PostgreSQL for hosted runs
  or in a final Geo Hub backup for legacy runs. The measured interval excludes fixture setup and backup.
- The JSON report includes nearest-rank latency percentiles by route, successful
  requests per second and errors. Latency includes HTTP, JSON decoding and
  validation. An expected denial is successful. There are no retries.
- The proposed local regression gates require at least 100 successful requests
  per second, p95 at most 500 ms and p99 at most 1,000 ms on **each** route,
  no response errors and matching persisted writes. A failed gate exits nonzero.
  Use `--cycles 1` only for a smoke test.

The closed-loop driver measures one local appliance with PostGIS spatial search
and either SQLite or PostgreSQL history. It does not establish capacity under sustained fixed
arrival rates, VPS ingress, object reads, distributed processing
or a particular customer traffic forecast. Rerun against the selected
candidate after changing storage paths. Keep load off shared environments.

## Local measurements on 2026-12-13

Docker Desktop on Apple Silicon supplied eight virtual CPUs and 12.48 GB shared
memory. The AMD64 PostGIS image was
`postgis/postgis@sha256:01a6a70e41e6c4467c8f55f6063555ed72db2d6662cd0d571040d42eadaeb6f6`.
The ARM64 integration artifact
`sha256:bb6ca5ada29f133975f2502e8258ef0794659de2ab48757f7b8ada0026d8f468`
passed the default run at 21:46 UTC. It handled 131,072 requests in 33.71 s
at 3,887.99 successful requests/s, with zero errors and 16,384 distinct persisted
writes.

| Operation | Requests | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: | ---: |
| Time windows | 65,536 | 7.99 | 12.63 | 25.94 |
| Spatial search | 32,768 | 7.12 | 12.40 | 25.68 |
| Scouting writes | 16,384 | 7.48 | 15.82 | 39.76 |
| Cross-tenant denials | 16,384 | 5.12 | 9.23 | 23.56 |
| All | 131,072 | 7.46 | 12.80 | 26.14 |

The AMD64 staging artifact
`sha256:6d3946bba973644fc136c92b146144cde74d3811e501835e9f0f51c4e720a342`
passed an extended run at 21:52 UTC under local AMD64 emulation. It handled
1,048,576 requests in 338.78 s at 3,095.12 successful requests/s. There were
zero errors. The backup verified 131,072 distinct persisted writes.

```sh
python3 -B scripts/gis_load.py agbot-staging:4c375dfdcd9050b14bf33e4e1fed8eccb5941093 --cycles 4096
```

| Operation | Requests | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: | ---: |
| Time windows | 524,288 | 10.09 | 17.40 | 29.67 |
| Spatial search | 262,144 | 8.60 | 16.99 | 29.75 |
| Scouting writes | 131,072 | 8.92 | 19.38 | 42.04 |
| Cross-tenant denials | 131,072 | 6.09 | 12.84 | 25.13 |
| All | 1,048,576 | 9.23 | 17.16 | 30.12 |

## Hosted PostgreSQL run on 2026-12-13

Use the recovery Python environment with psycopg installed. The legacy
image creates the source fixture. The driver migrates it before starting
the hosted server and measures only the hosted workload.

```sh
~/.local/share/agbot-staging-recovery/venv/bin/python -B scripts/gis_load.py \
  agbot:f612d4a2ac5742bfbc113fd71a9dbbe45a8755fc \
  --sqlite-image agbot:4c375dfdcd9050b14bf33e4e1fed8eccb5941093 --cycles 4096
```

On local ARM64 with 32 clients the hosted app served 1,048,576 requests
in 266.23 seconds (3,938.61 per second, p95 14.35 ms, p99 21.34 ms).
All route gates passed with zero errors. PostgreSQL contained all
131,072 distinct scouting writes.
