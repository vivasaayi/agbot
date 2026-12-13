"""Atomically refresh the PostGIS read model from a complete SQLite snapshot."""

import argparse
import base64
import json
import os
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing
from pathlib import Path


def boundary(shape):
    kind = shape.get("type")
    if kind in ("Polygon", "MultiPolygon"):
        if shape.get("crs", "EPSG:4326") != "EPSG:4326":
            raise ValueError("unsupported GeoJSON CRS")
        coords = shape["coordinates"]
    elif "type" not in shape and shape.get("crs") == "EPSG:4326":
        ring = [[p["longitude"], p["latitude"]] for p in shape["coordinates"]]
        if ring and ring[0] != ring[-1]:
            ring.append(ring[0])
        kind, coords = "Polygon", [ring]
    else:
        raise ValueError("expected WGS84 polygon or multipolygon")
    polygons = [coords] if kind == "Polygon" else coords
    if not polygons or not all(polygons):
        raise ValueError("empty geometry")
    for rings in polygons:
        for ring in rings:
            if len(ring) < 4 or ring[0] != ring[-1]:
                raise ValueError("open or incomplete polygon")
            for x, y in ring:
                if not -180 <= x <= 180 or not -90 <= y <= 90:
                    raise ValueError("coordinate out of range")
    return {"type": kind, "coordinates": coords}


def fields(path):
    if not path.is_file() or any(
        Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal", "-shm")
    ):
        raise ValueError("use a standalone SQLite snapshot")
    rows = []
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        for key, org, raw in db.execute(
            "SELECT field_id,owner,boundary_json FROM fields ORDER BY field_id"
        ):
            if not org or org.strip() in ("", "unassigned") or not key:
                raise ValueError("missing field identity or owner")
            rows.append(
                {
                    "entity": "field",
                    "id": key,
                    "org": org,
                    "boundary": boundary(json.loads(raw)),
                }
            )
    return rows


def products(path):
    # Match catalog::VISIBLE_PRODUCT. Never fall back to farm ownership when
    # a field reference is present, even if that field has been removed.
    sql = """
        SELECT p.product_id, p.field_id, p.kind, p.crs, p.bbox_min_x, p.bbox_min_y,
               p.bbox_max_x, p.bbox_max_y,
               CASE WHEN p.field_id IS NULL THEN a.owner ELSE f.owner END
        FROM catalog_products AS p
        LEFT JOIN fields AS f ON f.field_id=p.field_id
        LEFT JOIN farms AS a ON a.farm_id=p.farm_id
        WHERE p.status IN ('registered','published')
    """
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        for key, field, kind, crs, x1, y1, x2, y2, org in db.execute(sql):
            if not org or org.strip() in ("", "unassigned"):
                continue
            if not key or not kind:
                raise ValueError("missing product identity or kind")
            bounds = None
            # Match stac_catalog::crs_is_geographic. Unknown projections stay
            # searchable by ID/owner without pretending native units are degrees.
            if (crs or "").upper().replace(" ", "") in (
                "",
                "EPSG:4326",
                "OGC:CRS84",
                "CRS84",
                "WGS84",
            ) and any(x is not None for x in (x1, y1, x2, y2)):
                if None in (x1, y1, x2, y2) or not (
                    -180 <= x1 <= x2 <= 180 and -90 <= y1 <= y2 <= 90
                ):
                    raise ValueError("invalid geographic product bbox")
                bounds = [x1, y1, x2, y2]
            yield {
                "entity": "product",
                "id": key,
                "org": org,
                "field": field,
                "kind": kind,
                "bounds": bounds,
            }


def revisions(path):
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='spatial_revisions'"
        ).fetchone():
            raise ValueError(
                "migrate Geo Hub to schema version 5 before taking the snapshot"
            )
        for org, layer, revision in db.execute(
            "SELECT org_id,layer,revision FROM spatial_revisions"
        ):
            if org.strip() not in ("", "unassigned"):
                yield {
                    "entity": "revision",
                    "org": org,
                    "layer": layer,
                    "revision": revision,
                }


def source_ids(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='spatial_source'"
    ).fetchone():
        raise ValueError(
            "migrate Geo Hub to schema version 5 before taking the snapshot"
        )
    row = db.execute(
        "SELECT source_id,change_id FROM spatial_source WHERE singleton=1"
    ).fetchone()
    if not row or any(
        len(key) != 32 or not set(key) <= set("0123456789ABCDEF") for key in row
    ):
        raise ValueError("missing or invalid spatial source")
    return row


def refresh(
    path, cmd, *, rollback=False, expected_generation=None, initialize_empty=False
):
    """Run a single psql transaction. Limit memory to field rows and one product."""
    before = path.stat()
    field_rows = fields(path)
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        source, change = source_ids(db)
    if not field_rows and expected_generation is None and not initialize_empty:
        raise ValueError("use a populated snapshot for initial import")
    orgs = {r["org"] for r in field_rows}
    product_count = 0
    sql = Path(__file__).with_name("postgis_projection.sql").read_text()
    head, tail = sql.split("-- INPUT_ROWS")

    def encode(row):
        return (
            base64.b64encode(json.dumps(row, allow_nan=False).encode()).decode() + "\n"
        )

    with tempfile.TemporaryFile(mode="w+") as stream:
        if initialize_empty and not field_rows:
            # Fail under the advisory lock before touching an existing index.
            marker = "SELECT to_regnamespace('agbot') IS NULL AS initialize"
            if marker not in head:
                raise ValueError("missing initialization guard")
            head = head.replace(
                marker,
                """DO $$ BEGIN
                IF to_regnamespace('agbot') IS NOT NULL THEN
                    RAISE EXCEPTION 'refusing empty replacement';
                END IF;
            END $$;
            """ + marker,
            )
        stream.write(head)
        stream.write(
            encode(
                {
                    "entity": "source",
                    "source": source,
                    "change": change,
                    "generation": expected_generation,
                }
            )
        )
        for row in field_rows:
            stream.write(encode(row))
        for row in products(path):
            stream.write(encode(row))
            product_count += 1
            orgs.add(row["org"])
        for row in revisions(path):
            stream.write(encode(row))
        after = path.stat()
        if (
            not os.path.samestat(before, after)
            or before.st_mtime_ns != after.st_mtime_ns
        ):
            raise ValueError("SQLite snapshot changed while reading")
        counts = (len(field_rows), product_count, len(orgs))
        stream.write(
            tail.lstrip().replace("-- EXPECTED_COUNTS", ",".join(map(str, counts)))
        )
        stream.write("\nROLLBACK;\n" if rollback else "\nCOMMIT;\n")
        stream.seek(0)
        result = subprocess.run(
            cmd, stdin=stream, text=True, capture_output=True, check=False, timeout=900
        )
        if result.returncode:
            # psql diagnostics can contain private field IDs and coordinates.
            raise RuntimeError(
                "PostGIS projection rejected. Check server access, schema, geometry and organization parity."
            )
        return counts


def sync(path, cmd):
    """One scheduled pass. Open the live SQLite source read-only and take a standalone snapshot."""
    probe = subprocess.run(
        cmd,
        input="SELECT generation,source_id,change_id FROM agbot.refresh_state;\n",
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    parts = probe.stdout.strip().split("|")
    if probe.returncode or len(parts) != 3 or not all(parts):
        raise RuntimeError(
            "initialize the projection from a standalone backup before sync"
        )
    generation, source, change = parts
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / "projection.db"
        with closing(
            sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
        ) as db:
            local_source, local_change = source_ids(db)
            if local_source != source:
                raise ValueError("different SQLite source for this PostGIS projection")
            if local_change == change:
                return False
            deadline = time.monotonic() + 300

            # As in Geo Hub backup, produce a standalone snapshot directly.
            # Switching a WAL backup to DELETE can leave a stale SHM on macOS.
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
            db.execute("VACUUM INTO ?", (str(snapshot),))
        refresh(snapshot, cmd, expected_generation=int(generation))
        return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument(
        "--service",
        required=True,
        help="Dedicated libpq service name. Supply credentials via passfile.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Commit the synchronized read model, including removals.",
    )
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Use the live SQLite file for one conditional refresh. Requires --apply.",
    )
    args = parser.parse_args()
    os.environ["PGSERVICE"] = args.service
    command = ["psql", "-XqAt", "-w", "-v", "ON_ERROR_STOP=1"]
    if args.sync:
        if not args.apply:
            parser.error("--sync requires --apply")
        print(
            "Projection refreshed."
            if sync(args.snapshot, command)
            else "Projection unchanged."
        )
        raise SystemExit(0)
    result = refresh(
        args.snapshot,
        command,
        rollback=not args.apply,
    )
    action = "committed" if args.apply else "rolled back"
    print(
        f"Projection {action}. Fields {result[0]}, products {result[1]}, organizations {result[2]}."
    )
