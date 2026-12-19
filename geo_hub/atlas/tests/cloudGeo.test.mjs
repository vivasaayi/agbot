import assert from "node:assert/strict";
import test from "node:test";
import { referenceScan, sampleScan } from "../src/cloudGeo.ts";

const box = (r) => [
  [-r, -r],
  [r, -r],
  [r, r],
  [-r, r],
  [-r, -r],
];
const field = { type: "Polygon", coordinates: [box(0.01)] };
const hash = "a".repeat(64);
const meta = {
  version: 1,
  frame: "local-enu-yaw",
  field_id: "farm",
  acquired_at: "2026-01-01T00:00:00Z",
  pcd_sha256: hash,
  origin: [0, 0],
  ellipsoid_height_m: 120,
  yaw_deg: 0,
};
const parse = (overrides = {}, shape = field) =>
  referenceScan({ ...meta, ...overrides }, "farm", hash, shape);
test("coordinate order, clockwise rotation and ellipsoid height", () => {
  const scan = new Float32Array([3, 0, 1, 0, 3, 4, 2.5, 0, 6]);
  const east = [3 / 111319.49, 0];
  assert.equal(sampleScan(parse(), scan, east).height, 121);
  assert.equal(sampleScan(parse({ yaw_deg: 90 }), scan, east).height, 124);
  assert.equal(sampleScan(parse(), scan, [0, 0]), null);
  assert.equal(
    sampleScan(parse(), new Float32Array([1000, 0, 10]), [1000 / 111319.49, 0]),
    null,
  );
});
test("reject unbound, ambiguous and invalid sidecar metadata", () => {
  for (const patch of [
    { version: 2 },
    { frame: "unknown" },
    { field_id: "other" },
    { pcd_sha256: "b".repeat(64) },
    { origin: [0, 2] },
    { origin: [0, null] },
    { yaw_deg: 360 },
    { yaw_deg: null },
    { ellipsoid_height_m: Infinity },
    { acquired_at: "2025-02-29T00:00:00Z" },
    { acquired_at: "2026-01-01" },
  ])
    assert.throws(() => parse(patch));
  assert.throws(() => referenceScan(meta, "farm", hash, null));
});
test("polygon holes and multipolygon membership apply to origins and pins", () => {
  const shape = {
    type: "MultiPolygon",
    coordinates: [[box(0.01), box(0.001)]],
  };
  assert.throws(() => parse({}, shape));
  const ref = parse({ origin: [0.00101, 0] }, shape);
  assert.equal(
    sampleScan(ref, new Float32Array([-1.2, 0, 2]), [0.000999, 0]),
    null,
  );
});

import { droneAtScan } from "../src/cloudGeo.ts";
test("collocation only accepts a valid drone pixel within an hour of the scan", () => {
  const row = {
    source: "drone",
    source_id: "drone-1",
    acquired_at: "2026-01-01T00:20:00Z",
    grid_id: "abc",
    gsd_m_per_px: 0.1,
    value: 0.42,
    status: "valid",
  };
  for (const patch of [
    { source: "hls" },
    { grid_id: null },
    { status: "nodata" },
    { zone: {} },
    { acquired_at: "2026-01-01T01:00:01Z" },
  ]) {
    assert.equal(
      droneAtScan([{ ...row, ...patch }], meta.acquired_at),
      undefined,
    );
  }
  const match = droneAtScan(
    [row, { ...row, acquired_at: "2026-01-01T00:10:00Z" }],
    meta.acquired_at,
  );
  assert.equal(match.minutes, 10);
  assert.equal(match.row.value, 0.42);
});
