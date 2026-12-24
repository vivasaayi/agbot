#!/usr/bin/env bash
# Requires a local SQLite Geo Hub build and the sibling shared-auth debug binary,
# its Playwright installation, Chromium, Docker, OpenSSL and the bridge Python deps.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
work=$(mktemp -d /tmp/agbot-auth.XXXXXXXX)
db=
cleanup() {
  if [[ -n "$db" ]]; then docker container rm --force --volumes "$db" >/dev/null; fi
  python3 -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$work"
}
trap cleanup EXIT
export POSTGRES_PASSWORD="$(openssl rand -hex 24)"
db=$(docker run -d --rm -e POSTGRES_PASSWORD --tmpfs /var/lib/postgresql \
  -p 127.0.0.1::5432 postgres:18-bookworm)
port=$(docker port "$db" 5432/tcp | cut -d: -f2)
printf 'postgres://postgres:%s@127.0.0.1:%s/postgres' "$POSTGRES_PASSWORD" "$port" >"$work/db"
unset POSTGRES_PASSWORD
openssl genrsa -out "$work/signing.pem" 3072 2>/dev/null
openssl rsa -in "$work/signing.pem" -pubout -out "$work/issuer.pem" 2>/dev/null
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$work/tls.key" -out "$work/tls.crt" \
  -days 1 -subj /CN=atlas.test 2>/dev/null
for attempt in {1..60}; do
  if docker exec "$db" pg_isready -h 127.0.0.1 -U postgres >/dev/null; then
    node scripts/test-track3.cjs "$work"
    exit
  fi
  sleep 1
done
echo 'Disposable PostgreSQL did not become ready' >&2
exit 1
