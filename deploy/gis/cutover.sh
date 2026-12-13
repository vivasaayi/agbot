#!/bin/sh
# The coordinator must stop the application and verify the offline backup first.
set -eu
: "${GIS_WORKER:?}" "${GIS_PRIVATE:?}" "${GIS_APP_PROJECT:?}" "${COMPOSE_PROJECT_NAME:?}"
case "$GIS_APP_PROJECT:$COMPOSE_PROJECT_NAME" in
  agbot-staging:agbot-gis-integration) socket=agbot-staging_gis_socket ;;
  agbot-vps-staging:agbot-gis-staging) socket=agbot-gis-staging_socket ;;
  *) echo 'Unexpected GIS environment' >&2; exit 2 ;;
esac
app="${GIS_APP_PROJECT}-app-1"
test "$(docker inspect --format '{{.State.Status}}' "$app")" = exited
test "$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$app")" = "$GIS_APP_PROJECT"
test "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/opt/agbot/db"}}{{.Name}}{{end}}{{end}}' "$app")" = "${GIS_APP_PROJECT}_database"
docker compose --profile sync stop project publish
docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --pids-limit 128 --memory 1g --tmpfs /tmp:rw,nosuid,nodev,size=512m \
  --env-file "$GIS_PRIVATE/db.env" -e PGUSER=postgres -e PGHOST=/run/gis \
  -v "$socket:/run/gis:ro" -v "${GIS_APP_PROJECT}_database:/offline:ro" \
  -v "$GIS_PRIVATE/writer.url:/writer.url:ro" -v "$GIS_PRIVATE/snapshot.db:/snapshot.db:ro" \
  --entrypoint python "$GIS_WORKER" -B /srv/hosted_cutover.py
