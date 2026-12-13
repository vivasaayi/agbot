"""Opt-in Bürgewald raw capture check. Never combine unregistered camera pixels."""

import hashlib
import json
import sqlite3
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

import rasterio

SOURCE = "https://raw.githubusercontent.com/OpenDroneMap/odm_data_buergewald/003780e8881269c5f638a9dcb468d4ee13d2fbd8/images/"
BANDS = {
    3: (
        "Red",
        "a372bd986ceb00422783b0a1f71ae2239f6f79f25064d2438860b5da7e9b9af9",  # pragma: allowlist secret - public TIFF SHA-256
    ),
    4: (
        "NIR",
        "35aa2e7243c0e00e4a3abcfae97423780c5f9af86ae2c4c3da1567aad3d1572a",  # pragma: allowlist secret - public TIFF SHA-256
    ),
}


def check_capture(url, root, token):
    captures = []
    directory = root / "data" / "scenes" / "buergewald"
    directory.mkdir(parents=True)
    # Camera EXIF does not specify the time zone. Use UTC only for the fixture.
    stamp = "2024-03-07T10:48:40Z"
    for index, (band, expected) in BANDS.items():
        path = directory / f"IMG_0483_{index}.tif"
        with urlopen(SOURCE + path.name, timeout=30) as response:
            body = response.read(8 * 1024 * 1024)
        digest = hashlib.sha256(body).hexdigest()
        if digest != expected:
            raise ValueError(f"unexpected {band} TIFF checksum")
        path.write_bytes(body)
        with rasterio.open(path) as ds:
            xmp = ds.tags(ns="xml:XMP")["xml:XMP"]
            if (
                f"<Camera:BandName>{band}</Camera:BandName>" not in xmp
                or "<MicaSense:CaptureId>0CXsuM7QlJS6HCqgRbi2</MicaSense:CaptureId>"
                not in xmp
                or ds.tags(ns="EXIF")["EXIF_DateTimeOriginal"] != "2024:03:07 10:48:40"
                or ds.shape != (1088, 1456)
                or ds.dtypes != ("uint16",)
            ):
                raise ValueError(f"unexpected {band} capture metadata")
            pixels = ds.read(1)
            if pixels.min() == pixels.max():
                raise ValueError(f"constant {band} pixels")
        captures.append(
            {
                "capture_id": path.stem,
                "band": band,
                "kind": "multispectral_capture",
                "file_path": str(path),
                "checksum_sha256": digest,
                "size_bytes": len(body),
                "captured_at": stamp,
            }
        )
    scene = {
        "scene_id": "buergewald-0483",
        "sensor": "multispectral",
        "acquired_at": stamp,
        "data_path": str(directory),
        "metadata_json": json.dumps({"source": SOURCE, "fixture_utc_assumed": True}),
    }
    payload = json.dumps(
        {
            "source_id": "drone-buergewald",
            "session_id": "flight-0483",
            "platform": "RedEdge-P",
            "sensor": "multispectral",
            "scene": scene,
            "captures": captures,
        }
    )
    # Alter the last byte without changing the file length or manifest.
    nir = Path(captures[1]["file_path"])
    original = nir.read_bytes()
    for attempt, (auth, status) in enumerate(
        [(False, 401), (True, 400), (True, 200), (True, 400)]
    ):
        if attempt == 1:
            nir.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        if attempt == 2:
            with closing(sqlite3.connect(root / "hub.db")) as db:
                if db.execute(
                    "SELECT count(*) FROM catalog_products WHERE scene_id=?",
                    (scene["scene_id"],),
                ).fetchone()[0]:
                    raise RuntimeError("tampered capture partially registered")
            nir.write_bytes(original)
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "Bearer " + token
        with closing(
            HTTPConnection("127.0.0.1", urlsplit(url).port, timeout=10)
        ) as client:
            client.request("POST", "/api/ingest/drone-session", payload, headers)
            response = client.getresponse()
            if response.status != status:
                raise RuntimeError(f"expected {status}, received {response.status}")
            if status == 200:
                ids = json.loads(response.read())["product_ids"]
    for capture in captures:
        Path(capture["file_path"]).unlink()
    with closing(sqlite3.connect(root / "hub.db")) as db:
        rows = db.execute(
            "SELECT product_id,path,checksum_sha256,parameters_json FROM catalog_products WHERE level='l0' AND kind='multispectral_capture' AND scene_id=?",
            (scene["scene_id"],),
        ).fetchall()
    if len(rows) != 2 or sorted(ids) != sorted(row[0] for row in rows):
        raise RuntimeError("catalog does not match both original captures")
    expected = {capture["band"]: capture["checksum_sha256"] for capture in captures}
    for _, stored, digest, params in rows:
        path = Path(stored).resolve(strict=True)
        path.relative_to((root / "data" / "drone-captures").resolve())
        if (
            expected.pop(json.loads(params)["band"]) != digest
            or hashlib.sha256(path.read_bytes()).hexdigest() != digest
        ):
            raise RuntimeError("stored capture integrity mismatch")
    print(
        "RedEdge-P passed authorization, altered-byte rejection, verified private copies and replay rejection"
    )


def check_recovery(root):
    """Run offline after Hub shutdown, with the operator's originals gone."""
    from gis_recovery import recover, snapshot

    # The test server was forcibly terminated. Finish SQLite recovery on
    # this disposable database before invoking the offline backup utility.
    with closing(
        sqlite3.connect((root / "hub.db").as_uri() + "?mode=rw", uri=True)
    ) as db:
        if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            raise RuntimeError("disposable database still has an active writer")
    bundle = root / "drone-snapshot"
    digest = snapshot(root / "hub.db", [root / "data"], bundle)
    restored = root / "restored"
    recover(bundle, digest, restored)
    with closing(
        sqlite3.connect(
            (restored / "hub.db").as_uri() + "?mode=ro&immutable=1", uri=True
        )
    ) as db:
        rows = db.execute("""SELECT p.path,p.checksum_sha256,p.parameters_json
            FROM catalog_products p JOIN drone_sessions s ON s.scene_id=p.scene_id
            WHERE s.session_id='flight-0483' AND p.algorithm_id='drone.capture'""").fetchall()
    expected = dict(BANDS.values())
    for path, checksum, params in rows:
        relative = Path(path).relative_to(root / "data")
        recovered = restored / "data" / relative
        if (
            expected.pop(json.loads(params)["band"]) != checksum
            or hashlib.sha256(recovered.read_bytes()).hexdigest() != checksum
        ):
            raise RuntimeError("recovered band does not match the acquisition")
    if expected:
        raise RuntimeError("incomplete recovered session")
    print("Restored both pinned drone bands and the matching session ledger")
