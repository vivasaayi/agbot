import test from "node:test";
import assert from "node:assert/strict";
import { correlate } from "../src/context.ts";
const rows = [1, 2, 3, 4, 5].map((i) => ({
  source: "drone",
  source_id: "flight",
  grid_id: "a",
  gsd_m_per_px: 1,
  status: "valid",
  value: i / 10,
  acquired_at: "2026-08-0" + i + "T10:00:00Z",
}));
const samples = rows.map((r, i) => ({
  at: r.acquired_at,
  source: "west",
  metric: "soil",
  value: 50 - i,
}));
test("distinct UTC days, sensor, grid, coverage, time and station constrain pairing", () => {
  const [first] = correlate([...rows, rows[0]], rows[0], [
    ...samples,
    { ...samples[0], source: "east" },
  ]);
  assert.equal(first.pairs.length, 5);
  assert.ok(Math.abs(first.r + 1) < 1e-9);
  for (const patch of [
    { grid_id: "b" },
    { source_id: "new" },
    { gsd_m_per_px: 2 },
    { status: "nodata" },
    { zone: { valid_fraction: 0.4 } },
    { acquired_at: "2026-08-05T12:30:00Z" },
  ]) {
    assert.equal(
      correlate(
        [...rows.slice(0, 4), { ...rows[4], ...patch }],
        rows[0],
        samples,
      )[0].r,
      null,
    );
  }
});
test("no coefficient for constant data or future forecast issues", () => {
  assert.equal(
    correlate(
      rows,
      rows[0],
      samples.map((s) => ({ ...s, value: 1 })),
    )[0].r,
    null,
  );
  assert.deepEqual(
    correlate(
      rows,
      rows[0],
      samples.map((s) => ({
        ...s,
        metric: "rain",
        issued: "2026-09-01T00:00:00Z",
      })),
    ),
    [],
  );
});
