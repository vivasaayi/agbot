"""Pull, encrypt, verify and atomically retain staging-only recovery sets on the Mac."""

import argparse
import fcntl
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from gis_recovery import staging
from staging_recovery_drill import APP, GIS, drill, unpack

UTC_TIME = timezone.utc  # noqa: UP017 - current macOS system Python can rehearse
STATE = Path.home() / ".local/share/agbot-staging-recovery"
VAULT = Path.home() / "agbot-backups/staging"
PARTS = (
    "geo_hub.db",
    "data.tar.gz",
    "postgres.dump",
    "objects.tar.gz",
    "config.tar.gz",
)
HOSTED_PARTS = ("writer", *PARTS[1:])
GENERATION = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{16}")
SSH = [
    "ssh",
    "-T",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "BatchMode=yes",
    "-o",
    "ForwardAgent=no",
    "-o",
    "ClearAllForwardings=yes",
    "-o",
    "ControlPath=none",
    "-o",
    "ConnectTimeout=15",
    "-o",
    "ServerAliveInterval=30",
    "-o",
    "ServerAliveCountMax=3",
    "squarebrothers_vps",
]


def sources(hosted=False):
    # Only the rootless staging daemon and the two named projects are in scope.
    prefix = """set -eu
uid=$(id -u dockerapps)
dc() { sudo -n -u dockerapps env XDG_RUNTIME_DIR=/run/user/$uid DOCKER_HOST=unix:///run/user/$uid/docker.sock docker "$@"; }
"""

    def remote(project, service, command):
        container = f"{project}-{service}-1"
        return [
            *SSH,
            prefix + f"""
id=$(dc inspect -f '{{{{.Id}}}}' {container})
test "$(dc inspect -f '{{{{index .Config.Labels "com.docker.compose.project"}}}}' "$id")" = {project}
test "$(dc inspect -f '{{{{index .Config.Labels "com.docker.compose.service"}}}}' "$id")" = {service}
{command}""",
        ]

    temp = "/tmp/dr-" + secrets.token_hex(16) + ".db"
    commands = {
        "geo_hub.db": remote(
            APP,
            "app",
            f"""
trap 'dc exec "$id" rm -f {temp}' EXIT
dc exec "$id" geo_hub backup {temp} >/dev/null
dc exec "$id" cat {temp}""",
        ),
        "data.tar.gz": remote(
            APP, "app", 'dc exec "$id" tar -czf - -C /opt/agbot data'
        ),
        "postgres.dump": remote(
            GIS,
            "db",
            'dc exec -u postgres "$id" pg_dump --no-password -Fc -U postgres -d postgres',
        ),
        "objects.tar.gz": remote(GIS, "objects", 'dc exec "$id" tar -czf - -C /data .'),
        "config.tar.gz": [
            *SSH,
            "sudo -n -u dockerapps tar -czf - -C /home/dockerapps/.local/share/work-environments "
            + f"{APP}/environment.env {GIS}",
        ],
    }

    if hosted:
        del commands["geo_hub.db"]
        # Require the running container to be the hosted release.
        return {
            "writer": remote(
                APP,
                "app",
                """
test "$(dc inspect -f '{{index .Config.Labels "com.aruviatlas.gis.features"}}' "$id")" = hosted
printf postgres""",
            ),
            **commands,
        }
    return commands


def encrypt(source, dest, key, identity):
    nonce = secrets.token_bytes(12)
    enc = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    enc.authenticate_additional_data(identity.encode())
    with dest.open("xb") as out:
        out.write(nonce)
        while block := source.read(1024 * 1024):
            out.write(enc.update(block))
        out.write(enc.finalize())
        out.write(enc.tag)
        out.flush()
        os.fsync(out.fileno())


def decrypt(source, dest, key, identity):
    if source.is_symlink() or source.stat().st_size < 28:
        raise ValueError("invalid ciphertext")
    with source.open("rb") as src:
        nonce = src.read(12)
        size = src.seek(-16, os.SEEK_END) - len(nonce)
        dec = Cipher(algorithms.AES(key), modes.GCM(nonce, src.read(16))).decryptor()
        dec.authenticate_additional_data(identity.encode())
        src.seek(len(nonce))
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as out:
            try:
                while size:
                    block = src.read(min(size, 1024 * 1024))
                    if not block:
                        raise ValueError("incomplete ciphertext")
                    out.write(dec.update(block))
                    size -= len(block)
                out.write(dec.finalize())
                out.flush()
                os.link(out.name, dest)
            finally:
                Path(out.name).unlink()


def restore(folder, key, dest):
    if folder.is_symlink() or not GENERATION.fullmatch(folder.name):
        raise ValueError("unexpected backup name")
    with staging(dest) as work:
        parts = HOSTED_PARTS if (folder / "writer.gcm").exists() else PARTS
        for part in parts:
            decrypt(
                folder / (part + ".gcm"), work / part, key, folder.name + "/" + part
            )
        unpack(work / "config.tar.gz", work, {GIS, APP})
        unpack(work / "data.tar.gz", work, {"data"})
        return drill(work)


def collect(vault, key, commands):
    name = datetime.now(UTC_TIME).strftime("%Y%m%dT%H%M%SZ-") + secrets.token_hex(8)
    with tempfile.TemporaryDirectory(dir=vault) as tmp:
        folder = Path(tmp) / name
        folder.mkdir(mode=0o700)
        for part, command in commands.items():
            with subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            ) as proc:
                try:
                    encrypt(
                        proc.stdout, folder / (part + ".gcm"), key, name + "/" + part
                    )
                finally:
                    proc.stdout.close()
                if proc.wait():
                    raise subprocess.CalledProcessError(proc.returncode, [part])
        report = {"id": name, **restore(folder, key, Path(tmp) / "drill")}
        report["verified_at"] = datetime.now(UTC_TIME).isoformat()
        (folder / "verified.json").write_text(json.dumps(report))
        folder.rename(vault / name)
    return report


def private(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("unsafe recovery permissions")


def retain(vault, keep=14):
    expected = [
        {p + ".gcm" for p in parts} | {"verified.json"}
        for parts in (PARTS, HOSTED_PARTS)
    ]
    backups = sorted(
        p
        for p in vault.iterdir()
        if GENERATION.fullmatch(p.name)
        and not p.is_symlink()
        and p.is_dir()
        and {child.name for child in p.iterdir()} in expected
        and all(child.is_file() and not child.is_symlink() for child in p.iterdir())
    )
    for folder in backups[:-keep]:
        shutil.rmtree(folder)


def main():
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="action", required=True)
    sub.add_parser("init")
    sub.add_parser("backup").add_argument("--hosted", action="store_true")
    check = sub.add_parser("drill")
    check.add_argument("id")
    check.add_argument("--recover-to", type=Path)
    args = cli.parse_args()
    for directory in (VAULT, STATE):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        private(directory)
    keyfile = STATE / "key"
    if args.action == "init":
        with keyfile.open("xb") as key:
            key.write(secrets.token_bytes(32))
        return
    private(keyfile)
    key = keyfile.read_bytes()
    if len(key) != 32:
        raise ValueError("invalid AES-256 recovery key")
    endpoint = subprocess.check_output(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
        text=True,
    )
    if os.environ.get("DOCKER_HOST") or not endpoint.startswith("unix://"):
        raise ValueError("local Docker required")
    with (STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "backup":
            report = collect(VAULT, key, sources(args.hosted))
            retain(VAULT)
        else:
            if not GENERATION.fullmatch(args.id):
                raise ValueError("invalid recovery ID")
            with tempfile.TemporaryDirectory(dir=VAULT) as tmp:
                dest = args.recover_to or Path(tmp) / "verified"
                private(dest.parent)
                report = restore(VAULT / args.id, key, dest)
        print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - never log credentials or remote payloads
        stage = (
            exc.cmd[0]
            if isinstance(exc, subprocess.CalledProcessError)
            and isinstance(exc.cmd, list)
            and exc.cmd[0] in (*PARTS, "writer")
            else ""
        )
        print("Staging recovery failed", type(exc).__name__, stage, file=sys.stderr)
        sys.exit(1)
