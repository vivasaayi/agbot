import test from "node:test";
import assert from "node:assert/strict";
import { fuse } from "../src/fusion.ts";
const row = (day, source, value) => ({
  acquired_at: "2023-05-0" + day + "T00:00:00Z",
  source,
  source_id: source + "-v1",
  value,
  product_id: source + day,
  gsd_m_per_px: 30,
  status: "valid",
  grid_id: "grid-a",
});
const pairs = [1, 2, 3].flatMap((day) => [
  row(day, "landsat", day / 10),
  row(day, "hls", day / 10 + 0.1),
]);
test("uses independent dates, preserves raw data, combines sources once per day", () => {
  const result = fuse([...pairs, row(4, "landsat", 0), row(5, "unknown", 1)]);
  assert.equal(result.reference, "hls-v1");
  assert.equal(result.daily.length, 4);
  assert.equal(result.daily[0].products.length, 2);
  assert.ok(Math.abs(result.daily[3].value - 0.1) < 1e-8);
  assert.equal(result.fits[0].pairs, 3);
  assert.equal(pairs[0].value, 0.1);
});
test("duplicate dates, poor coverage, missing readings and different grids cannot establish calibration", () => {
  for (const replacement of [
    { value: null },
    { status: "nodata" },
    { zone: { valid_fraction: 0.3 } },
    { gsd_m_per_px: 10 },
    { grid_id: "shifted" },
    { grid_id: null },
    { source_id: "landsat-v2" },
  ]) {
    const result = fuse([
      ...pairs.slice(0, 5),
      { ...pairs[5], ...replacement },
      ...pairs.slice(0, 4),
    ]);
    assert.equal(result.daily.length, 0);
  }
});
test("rejects offsets that worsen held-out agreement", () => {
  const result = fuse(
    [1, 2, 3].flatMap((d) => [
      row(d, "landsat", 0.3),
      row(d, "hls", d === 3 ? 0.1 : 0.4),
    ]),
  );
  assert.equal(result.daily.length, 0);
});

import { fusionForSelection } from "../src/fusion.ts";
test("uses server evidence for matching samples and labels local recomputation", () => {
  const server = fuse(pairs);
  const result = fusionForSelection(pairs, server);
  assert.equal(result.engine, "server");
  assert.strictEqual(result.evidence, server);
  assert.equal(fusionForSelection(pairs, undefined).engine, "browser");
  const missed = fusionForSelection(pairs.slice(1), server);
  assert.equal(missed.engine, "browser");
  assert.equal(missed.evidence.daily.length, 0);
});

test("same-sensor ties use stable reference grids and skip malformed dates", () => {
  const other = row(3, "landsat", 0.5);
  const a = { ...other, grid_id: "grid-b", product_id: "second" };
  const b = { ...other, acquired_at: "not a date", product_id: "bad" };
  assert.equal(fuse([a, other]).grid, "grid-a");
  assert.equal(fuse([b, other]).grid, "grid-a");
});

test("daily evidence cannot reuse a product, move dates or cross grids", () => {
  for (const tamper of [
    (fit) => fit.daily[0].products.push(fit.daily[0].products[0]),
    (fit) => {
      fit.daily[0].day = "2001-02-03";
    },
    (fit) => {
      fit.daily[0].value = null;
    },
    (fit) => {
      fit.grid = "different";
    },
    (fit) => {
      fit.daily.pop();
    },
    (fit) => {
      fit.fits[0].accepted = false;
    },
  ]) {
    const bad = fuse(pairs);
    tamper(bad);
    const result = fusionForSelection(pairs, bad);
    assert.equal(result.engine, "browser");
    assert.deepEqual(result.evidence, fuse(pairs));
  }
});
