#!/bin/sh
# Run from the private GIS directory. Never trace or log credential arguments.
set -eu
umask 077
db() { docker compose exec -T db psql -XqAt -v ON_ERROR_STOP=1 -U postgres; }
if [ "$(echo "SELECT to_regnamespace('raster') IS NULL" | db)" = t ]; then
    db < raster_authority.sql
fi
if [ "$(echo "SELECT count(*) FROM pg_roles WHERE rolname='gis_reader'" | db)" = 0 ]; then
    db < roles.sql
fi
# Pass secrets on stdin. rc reads its admin credentials inside the storage container.
{
    cat <<'SCRIPT'
set -eu
export HOME=/tmp SSL_CERT_FILE=/tls/rustfs_cert.pem
export RC_HOST_local="https://$RUSTFS_ACCESS_KEY:$RUSTFS_SECRET_KEY@localhost:9000"
rc bucket create -p local/agbot-ndvi
rc bucket version enable local/agbot-ndvi
SCRIPT
    for role in worker load; do
        grep '^AWS_\(ACCESS_KEY_ID\|SECRET_ACCESS_KEY\)=' "$role.env"
        echo "role=$role"
        printf "cat > /tmp/%s.json <<'POLICY'\n" "$role"
        cat "$role.json"
        printf '\nPOLICY\n'
        cat <<'SCRIPT'
if ! rc admin user info local "$AWS_ACCESS_KEY_ID" >/dev/null 2>&1; then
    rc admin user add local "$AWS_ACCESS_KEY_ID" "$AWS_SECRET_ACCESS_KEY"
fi
rc admin policy create local "gis-$role" "/tmp/$role.json"
rc admin policy attach local "gis-$role" --user "$AWS_ACCESS_KEY_ID"
SCRIPT
    done
} | docker compose exec -T objects sh
