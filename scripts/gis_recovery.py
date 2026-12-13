"""Offline Geo Hub backup and isolated recovery. Stop writers before snapshot."""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def tree(path):
    if path.is_symlink():
        raise ValueError("symbolic links are not supported")
    if path.is_file():
        yield path
    elif path.is_dir():
        for child in path.iterdir():
            yield from tree(child)
    else:
        raise ValueError("missing or unsupported artifact")


@contextmanager
def staging(dest):
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(dest)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        folder = Path(tmp) / "stage"
        folder.mkdir(mode=0o700)
        yield folder
        if dest.exists() or dest.is_symlink():
            raise FileExistsError(dest)
        folder.rename(dest)


def validate(db_path, artifacts, *, landsat_references=False):
    external = 0
    with closing(
        sqlite3.connect(db_path.as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("database integrity check failed")
        db.execute("SELECT field_id, owner FROM fields LIMIT 0")
        columns = {row[1] for row in db.execute("PRAGMA table_info(catalog_products)")}
        kind_column = "kind" if landsat_references and "kind" in columns else "NULL"
        rows = db.execute(
            f"SELECT path, parameters_json, checksum_sha256, {kind_column} FROM catalog_products"
        )
        for path, params, checksum, kind in rows:
            bands = json.loads(params).get("bands", {})
            refs = [(path, checksum)] if path else []
            # Landsat source band references point to the provider. Only the
            # local scene manifest and derived products belong to the appliance.
            if (
                kind
                in {
                    "band_red",
                    "band_nir08",
                    "band_qa_aerosol",
                    "band_qa_pixel",
                    "band_qa_radsat",
                }
                and checksum is None
                and path
                and path.startswith("s3://usgs-landsat/collection02/level-2/")
                and path.endswith(".TIF")
                and ".." not in path
            ):
                external += 1
                refs = []
            if isinstance(bands, dict):
                refs.extend(
                    (bands[k], None) for k in ("red", "green", "blue") if k in bands
                )
            for name, expected in refs:
                actual = artifacts.get(str(Path(name).resolve()))
                if not actual or (expected and actual != expected.lower()):
                    raise ValueError("catalog artifact missing or checksum mismatch")

    return external


def snapshot(database, roots, dest):
    """Collect the database and explicitly selected storage roots under original names."""
    if not roots or database.is_symlink() or not database.is_file():
        raise ValueError("expected a database and at least one storage root")
    for root in roots:
        if root.is_symlink() or root.resolve() in (
            dest.resolve(),
            *dest.resolve().parents,
        ):
            raise ValueError("invalid or recursive storage root")
        if root.resolve() in (database.resolve(), *database.resolve().parents):
            raise ValueError("keep the database separate from artifact roots")
    with staging(dest) as stage:
        payload = stage / "payload"
        payload.mkdir()
        db_path = payload / "hub.db"
        with (
            closing(
                sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
            ) as src,
            closing(sqlite3.connect(db_path)) as out,
        ):
            src.backup(out)
        artifacts = {}
        locations = {}
        for root in roots:
            if root.name in locations or root.name in ("", ".", "..", "hub.db"):
                raise ValueError("storage roots need unique basenames")
            locations[root.name] = str(root.resolve())
            if root.is_dir():
                (payload / root.name).mkdir()
            for source in tree(root):
                target = payload / root.name / source.relative_to(root)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                artifacts[str(source.resolve())] = sha256(target)
        validate(db_path, artifacts)
        manifest = stage / "manifest.json"
        files = {str(f.relative_to(payload)): sha256(f) for f in tree(payload)}
        manifest.write_text(
            json.dumps(
                {"version": 1, "roots": locations, "files": files}, sort_keys=True
            )
        )
        digest = sha256(manifest)
    return digest


def recover(bundle, digest, dest):
    """Verify against a separately stored receipt and publish only to a fresh directory."""
    manifest = bundle / "manifest.json"
    if manifest.is_symlink() or sha256(manifest) != digest:
        raise ValueError("manifest digest mismatch")
    meta = json.loads(manifest.read_bytes())
    if meta["version"] != 1 or bundle.resolve() in (
        dest.resolve(),
        *dest.resolve().parents,
    ):
        raise ValueError("invalid recovery target or bundle version")
    payload = bundle / "payload"
    with staging(dest) as stage:
        files = {}
        for source in tree(payload):
            rel = source.relative_to(payload)
            if str(rel) not in meta["files"]:
                raise ValueError("unexpected file in snapshot")
            target = stage / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            files[str(rel)] = sha256(target)
        if files != meta["files"] or "hub.db" not in files:
            raise ValueError("missing or damaged recovery files")
        for name in meta["roots"]:
            if Path(name).name != name or name in ("", ".", ".."):
                raise ValueError("invalid root name")
            if name not in files:
                (stage / name).mkdir(exist_ok=True)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="command", required=True)
    create = cmds.add_parser("snapshot")
    create.add_argument("database", type=Path)
    create.add_argument("destination", type=Path)
    create.add_argument("roots", type=Path, nargs="+")
    restore = cmds.add_parser("recover")
    restore.add_argument("bundle", type=Path)
    restore.add_argument("digest")
    restore.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.command == "snapshot":
        print(snapshot(args.database, args.roots, args.destination))
    else:
        recover(args.bundle, args.digest, args.destination)
