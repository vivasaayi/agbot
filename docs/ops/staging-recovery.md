# Encrypted staging recovery

Scheduling is disabled by default. Run a manual hosted backup after
cutover and after significant changes. The daily target below only
applies if scheduling is separately enabled.

When installed and enabled, the Mac pulls a backup from the Square Brothers VPS at 03:15 local time every
day when the user agent, Docker Desktop and SSH identity are available. There
is no inbound connection to the Mac and no backup key or deletion authority
on the VPS. The job never stops a service. It uses the rootless Docker daemon
and checks the Compose project and service labels before executing a command.

The proposed staging recovery point target is one day. Check the latest
verified timestamp every morning. A logged-out Mac, unavailable identity,
host outage or failed drill can miss that target. Keep the previous backup
and investigate a nonzero exit, a failure log entry or no recent success.
Measure the recovery time with a full drill before agreeing on a recovery
time objective. This job has no independent pager or third-site replica.

## Prepare a trusted recovery Mac

Require encrypted local storage, a user-private home, enough space for 14
full backups plus decrypted scratch space and a trusted local Docker daemon.
Allow access to the operator and designated backup custodian only. Preserve
the verified SSH host key for the existing `squarebrothers_vps` alias. The
identity must work with batch mode and forwarding disabled. Configure a
restricted backup identity where supported. The script uses the operator's
existing SSH access and noninteractive sudo as dockerapps.

From the reviewed checkout, run once with Python 3.12 and Docker Desktop.

```sh
set -eu
umask 077
R="$HOME/.local/share/agbot-staging-recovery"
mkdir -p "$R"
python3.12 -m venv "$R/venv"
py="$R/venv/bin/python"
"$py" -m pip install -r deploy/recovery/requirements.txt
"$py" -B scripts/test-staging-recovery.py
"$py" -B scripts/staging_recovery.py init
```

Escrow `$R/key` in an independent approved secret store before relying on
the backup. This random 32-byte key is required for all generations and
`init` refuses to overwrite it. Never include the key with exported ciphertext.
Protect the trusted Mac itself. An attacker who controls this account could
read the key and backups. For key rotation preserve the old key and separate
its generations before provisioning a new key.

## Verify and enable the schedule

```sh
"$py" -B scripts/staging_recovery.py backup --hosted
plist=$("$py" -B deploy/recovery/launchagent.py)
plutil -lint "$plist"
launchctl bootstrap "gui/$(id -u)" "$plist"
job="gui/$(id -u)/com.aruviatlas.agbot.staging-recovery"
launchctl kickstart "$job"
launchctl print "$job"
```

A successful run publishes a generation under `~/agbot-backups/staging`
with a random suffix and UTC timestamp. The agent stores counts and verified
times in `$R/verified.log` and diagnostics in `$R/failure.log`. The job locks
against concurrent execution. It expires older complete generations only
after a fresh successful drill. Its installer snapshots the scripts in a
directory identified by their content digest. To upgrade, wait for any
running job to finish, use `launchctl bootout "$job"`, move the matching plist
outside LaunchAgents and repeat setup from the new reviewed release.
Updating the checkout alone leaves the existing job pinned.

## What is verified

Hosted backups verify the running app label and record a PostgreSQL
writer marker. Legacy installations omit --hosted and capture an online
SQLite snapshot instead. The remaining four streams cover the appliance
data tree, a full PostgreSQL custom-format dump, a single-node RustFS data
archive including version metadata and both staging configurations. Every
stream uses AES-256-GCM with a random 12-byte nonce, the generation and
component name as authenticated data and a 16-byte tag. Each file stores
nonce, ciphertext and tag in that order. Keep the directory name intact.
Decrypted staging files exist temporarily in private working directories.
Inspect scratch directories after an abrupt termination.

Every run checks referenced files and catalog digests against the
authoritative database (including SQLite integrity on legacy sets),
restores PostgreSQL into a disposable network-isolated cluster with NOLOGIN
roles, checks raster row security, then opens the restored RustFS archive on
a random loopback port and reads every pinned asset version. The drill
compares sizes and SHA-256 digests using the restored server-side encryption
key. Read the verified counts including the appliance schema table count.
A zero count warrants investigation if migration or ingest was expected.

This is an online sequence of snapshots. Avoid deployments, key changes
and destructive file changes during the job. A consistency failure rejects
the new backup. Independently mutable unreferenced files and IAM changes
are outside the transactional coverage. Retain a coordinated cold backup
before a disruptive migration. The disposable database allows 512 MiB
including indexes. The RustFS scratch volume allows 2 GiB. Provision larger
isolated targets before exceeding those limits. Validate an upgrade of the
pinned database or object-store image against old archives.

## Recover after host loss

From a trusted recovery machine, restore the encrypted generation to its
original location and its escrowed key to `$R/key` with owner-only modes.
Use the generation ID from the independent success record.

```sh
"$py" -B scripts/staging_recovery.py drill "$id"
scratch=$(mktemp -d "$R/recover.XXXXXXXX")
"$py" -B scripts/staging_recovery.py drill "$id" --recover-to "$scratch/verified"
```

The first command discards the decrypted working set. The second leaves
verified plaintext in a new directory and refuses an existing destination.
Both run without contacting the VPS. Treat all recovered files, including
the restored credential files, as sensitive.

On a **new isolated target**, recreate the staging account and networks via
infrastructure automation. Start with empty volumes and keep writers off.
Restore the private configuration with the expected permissions for each
mount. Recover the data tree at its original appliance path. Only legacy
sets require a SQLite file. Hosted sets require the gis_writer role and
the hosted build with its private connection files. Initialize an empty PostgreSQL database from template0 and provision
the group and service roles from reviewed infrastructure. Use
`pg_restore --exit-on-error --single-transaction --no-owner` with
`postgres.dump`. The dump contains schema and data. Cluster login credentials
and memberships must be provisioned separately. Avoid re-inserting principal
rows from bootstrap SQL. Restore `objects.tar.gz` to an empty RustFS data
volume as its service UID, using the original master key and compatible
image. Check tenant denial, versioned reads, portal authentication and data
counts before resuming workers. Rotate service credentials if compromise is
suspected. Require a separate release decision for traffic changes. Dispose
of decrypted scratch data after recovery under the host data policy.

Provider-hosted USGS Landsat Collection 2 L2 band references without a
catalog checksum are preserved as references. The drill reports these
separately. No provider-hosted source imagery is bundled. Local manifests,
derivatives and all pinned RustFS objects must pass verification.
