#!/bin/sh
# Import a sealed snapshot into a fresh or matching isolated GIS project.
set -eu
case "${1:-}" in
  rehearse) set -- ;;
  apply) set -- --apply ;;
  *) echo "Specify rehearse or apply" >&2; exit 2 ;;
esac
docker run --rm -i --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
    --pids-limit 128 --memory 1g --tmpfs /tmp:rw,nosuid,nodev,size=512m \
    --env-file "$GIS_PRIVATE/db.env" -e PGUSER=postgres -e PGHOST=/run/gis \
    -v "${COMPOSE_PROJECT_NAME}_socket:/run/gis:ro" --entrypoint python "$GIS_WORKER" \
    -B /srv/appliance_migration.py - "$@" < "$GIS_PRIVATE/snapshot.db"
docker compose run --rm -T --no-deps load migrate agbot-ndvi /snapshot.db /opt/agbot/data "$@"
