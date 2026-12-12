import test from "node:test";
import assert from "node:assert/strict";
import { geometry, timeline, position } from "../src/history.ts";
test("legacy rings close in longitude,latitude order, GeoJSON holes survive", () => {
  const ring = [
    [10, 20],
    [11, 21],
    [10, 21],
  ];
  assert.deepEqual(
    geometry({
      coordinates: ring.map(([longitude, latitude]) => ({
        longitude,
        latitude,
      })),
    }).coordinates[0],
    [...ring, ring[0]],
  );
  const polygon = {
    type: "Polygon",
    coordinates: [
      [...ring, ring[0]],
      [
        [10, 20],
        [10, 21],
        [11, 21],
        [10, 20],
      ],
    ],
  };
  assert.deepEqual(geometry({ geometry: polygon }), polygon);
  assert.equal(geometry(null), null);
});
test("timeline preserves gaps, deduplicates pages and filters by source and date", () => {
  const a = {
    product_id: "a",
    source: "landsat",
    acquired_at: "2025-04-01T00:00:00Z",
    value: 0,
  };
  const b = {
    ...a,
    product_id: "b",
    source: "sentinel2",
    acquired_at: "2025-05-01T00:00:00Z",
    value: null,
  };
  assert.deepEqual(timeline([b, a, a], "", "", ""), [a, b]);
  assert.deepEqual(timeline([b, a], "landsat", "", "2025-04-01"), [a]);
  assert.deepEqual(timeline([b, a], "", "2025-05-01", ""), [b]);
  assert.equal(position([a], a), 0.5);
  assert.equal(position([a, b], b), 1);
});

test("malformed geometry and dates cannot crash the inspector", () => {
  assert.equal(geometry({ type: "Polygon", coordinates: [] }), null);
  assert.equal(geometry({ type: "MultiPolygon", coordinates: [[]] }), null);
  assert.equal(
    geometry({
      type: "Polygon",
      coordinates: [
        [
          [200, 0],
          [1, 1],
          [2, 2],
          [200, 0],
        ],
      ],
    }),
    null,
  );
  assert.deepEqual(timeline([{ acquired_at: "invalid" }], "", "", ""), []);
});
