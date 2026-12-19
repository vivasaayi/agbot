import test from "node:test";
import assert from "node:assert/strict";
import { compareSeasons } from "../src/season.ts";

const row = (date, value, overrides = {}) => ({
  acquired_at: date + "T12:00:00Z",
  source: "landsat",
  source_id: "L9",
  product_id: date + "-" + value,
  grid_id: "grid",
  gsd_m_per_px: 30,
  status: "valid",
  value,
  ...overrides,
});
const records = [
  row("2024-06-01", 0.5),
  row("2024-06-21", 1),
  row("2025-06-01", 0.25),
  row("2025-06-30", 0.5),
];

test("weights each UTC day once and compares only the matching 30-day windows", () => {
  const rows = [
    ...records,
    row("2024-05-31", 0),
    row("2024-07-01", 1),
    row("2025-05-31", 1),
    row("2025-06-30", 1, { acquired_at: "2025-07-01T01:00:00+05:30" }),
    records[3],
  ];
  const result = compareSeasons(rows);
  assert.deepEqual(result.current, {
    start: "2025-06-01",
    end: "2025-06-30",
    days: 2,
    median: 0.5,
  });
  assert.deepEqual(result.previous, {
    start: "2024-06-01",
    end: "2024-06-30",
    days: 2,
    median: 0.75,
  });
  assert.equal(result.delta, -0.25);
  assert.deepEqual(compareSeasons(rows.reverse()), result);
});

test("a matched pair of independent days is required on each side", () => {
  for (const patch of [
    { source_id: "other" },
    { source: "unknown" },
    { grid_id: "shifted" },
    { grid_id: null },
    { gsd_m_per_px: 10 },
    { gsd_m_per_px: NaN },
    { status: "nodata" },
    { value: Infinity },
    { value: null },
    { acquired_at: "invalid" },
    { acquired_at: records[0].acquired_at },
  ]) {
    const result = compareSeasons([
      records[0],
      { ...records[1], ...patch },
      ...records.slice(2),
    ]);
    assert.equal(result.delta, null);
  }
  assert.equal(compareSeasons(records.filter((_, i) => i !== 2)).delta, null);
  assert.equal(compareSeasons([]), null);
});

test("poor zone support and mixed point and zone histories cannot establish change", () => {
  const zones = records.map((r) => ({ ...r, zone: { valid_fraction: 0.8 } }));
  assert.equal(compareSeasons(zones).delta, -0.375);
  for (const zone of [
    undefined,
    { valid_fraction: 0.79 },
    { valid_fraction: null },
    { valid_fraction: NaN },
  ]) {
    assert.equal(
      compareSeasons([{ ...zones[0], zone }, ...zones.slice(1)]).delta,
      null,
    );
  }
});

test("February 29 uses February 28 in the prior year and keeps windows equal", () => {
  const result = compareSeasons([
    row("2023-01-30", 0),
    row("2023-02-28", 1),
    row("2024-01-31", 0),
    row("2024-02-29", 1),
  ]);
  assert.equal(result.previous.end, "2023-02-28");
  assert.equal(result.delta, 0);
});

test("an unmatched newer sensor cannot silently fall back to an older comparison", () => {
  const result = compareSeasons([
    ...records,
    row("2025-07-01", 0, { source_id: "L8" }),
  ]);
  assert.equal(result.source, "L8");
  assert.equal(result.delta, null);
});

test("five calendar windows retain gaps and return to leap day", () => {
  const result = compareSeasons([
    row("2020-02-28", 0.2),
    row("2020-02-29", 0.4),
    row("2022-02-27", 0.6),
    row("2022-02-28", 0.8),
    row("2024-02-28", 0.7),
    row("2024-02-29", 0.9),
  ]);
  assert.deepEqual(
    result.windows.map((w) => w.end),
    ["2024-02-29", "2023-02-28", "2022-02-28", "2021-02-28", "2020-02-29"],
  );
  assert.deepEqual(
    result.windows.map((w) => w.days),
    [2, 0, 2, 0, 2],
  );
  assert.equal(result.delta, null);
  assert.equal(result.windows[2].median, 0.7);
});
