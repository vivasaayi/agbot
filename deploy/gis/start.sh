#!/bin/sh
set -eu
: "${COMPOSE_PROJECT_NAME:?}" "${GIS_APP_PROJECT:?}" "${GIS_PRIVATE:?}" "${GIS_WORKER:?}"
test "$PWD" = "$GIS_PRIVATE"
docker compose up -d --wait db objects
sh bootstrap.sh >/dev/null
sql() { docker compose exec -T db psql -U postgres -XqAt -v ON_ERROR_STOP=1 -c "$1"; }
if [ "$(sql "SELECT to_regnamespace('agbot') IS NULL")" = t ]; then
    docker compose run --rm -T --no-deps project initialize
fi
sql 'REVOKE CREATE ON DATABASE postgres FROM gis_sync'
sh import.sh rehearse
sh import.sh apply
docker compose --profile active --profile sync up -d --wait --wait-timeout 150
test "$(sql "SELECT count(*) FROM raster.assets WHERE state<>'ready'")" = 0
