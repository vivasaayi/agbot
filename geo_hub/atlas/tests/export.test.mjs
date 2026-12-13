import test from "node:test";
import assert from "node:assert/strict";
import { observationsCsv, selectionGeoJSON } from "../src/export.ts";
const row = {
  product_id: "=danger()",
  acquired_at: "2026-01-01T00:00:00Z",
  scene_id: 'abc,"test"',
  source: "landsat",
  status: "valid",
  value: 0,
  zone: {
    total_pixels: 2,
    valid_pixels: 1,
    valid_fraction: 0.5,
    mean: 0,
    median: 0,
    p10: 0,
    p90: 0,
  },
};
test("CSV preserves zeros and gaps and escapes text for spreadsheets", () => {
  const csv = observationsCsv("field", "ndvi", [
    row,
    { ...row, value: null, zone: undefined, status: "unavailable" },
  ]);
  const [header, valid, gap] = csv.trim().split("\r\n");
  assert.match(header, /valid_fraction/);
  assert.match(valid, /0\.5/);
  assert.match(valid, /"'=danger\(\)"/);
  assert.match(valid, /"abc,""test"""/);
  assert.match(valid, /,0,/);
  assert.match(gap, /"unavailable",,+$/);
});
test("zone export closes the ring once and retains product evidence", () => {
  const zone = [
    [10, 20],
    [11, 20],
    [11, 21],
  ];
  const result = selectionGeoJSON("field", "ndvi", [row], zone, 1.2);
  assert.deepEqual(result.geometry.coordinates, [[...zone, zone[0]]]);
  assert.deepEqual(result.properties.observations, [row]);
  assert.equal(zone.length, 3);
});
test("zone evidence carries units without changing index values", () => {
  assert.match(observationsCsv("field", "lst", [row]), /"lst","K",/);
  assert.equal(
    selectionGeoJSON(
      "field",
      "ndvi",
      [row],
      [
        [1, 2],
        [2, 3],
        [1, 3],
      ],
      1,
    ).properties.unit,
    "1",
  );
});
