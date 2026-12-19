import test from "node:test";
import assert from "node:assert/strict";
import { fieldYear, reviewOrder } from "../../web/portal/js/dashboard.js";

const now = Date.parse("2026-05-10T12:00:00Z");
const points = [
  { t: "2025-05-31", value: 0.1 },
  { t: "2025-06-01", value: 0 },
  { t: "2025-06-01T10:00Z", value: 0.4 },
  { t: "2026-05-10", value: 0.8 },
  { t: "2026-05-11", value: 0.1 },
];
const series = {
  field_id: "A",
  metric: "sat.ndvi.mean",
  harmonization: [],
  per_source: { a: [], b: points },
  merged: [],
};
const log = {
  total: 2,
  activities: [
    {
      field_id: "A",
      occurred_at: "2026-05-02T02:00Z",
      activity_type: "scouting",
    },
  ],
};

test("rolling year uses one comparable source, credits zero and reports partial activity pages", () => {
  const year = fieldYear("A", series, log, null, now);
  assert.equal(year.source, "b");
  assert.equal(year.months.length, 12);
  assert.equal(year.months[0].month, "2025-06");
  assert.equal(year.months[0].mean, 0.2);
  assert.equal(year.months[1].mean, null);
  assert.equal(year.months[1].events, null);
  assert.equal(year.months[11].mean, 0.8);
  assert.deepEqual(year.months[11].events, ["scouting"]);
  assert.equal(year.partial, true);
  assert.equal(year.total, 2);
});

test("field or metric mismatch and failed requests are unavailable, distinct from zero", () => {
  const year = fieldYear(
    "B",
    series,
    log,
    { ...series, screening: { status: "decline" } },
    now,
  );
  assert.equal(year.total, null);
  assert.equal(year.source, null);
  assert.equal(year.signal, null);
  const wrong = fieldYear("A", { ...series, metric: "wrong" }, null, null, now);
  assert.equal(wrong.source, null);
  const empty = fieldYear(
    "A",
    { ...series, per_source: {} },
    { activities: [], total: 0 },
    null,
    now,
  );
  assert.equal(empty.total, 0);
  assert.equal(empty.source, "No observations");
  assert.deepEqual(empty.months[0].events, []);
});
test("review prioritizes recent alerts then open decisions, preserving card order", () => {
  const cards = [
    { name: "Z" },
    { name: "D", open_recommendations: 4 },
    { name: "A", recent_alerts_7d: 2 },
  ];
  assert.deepEqual(
    reviewOrder(cards).map((c) => c.name),
    ["A", "D", "Z"],
  );
  assert.equal(cards[0].name, "Z");
});
