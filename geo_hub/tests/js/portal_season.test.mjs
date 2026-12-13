import test from "node:test";
import assert from "node:assert/strict";
import {
  seasonRows,
  reportSources,
  seasonCSV,
  screeningMessage,
  monthOffset,
  fieldAlerts,
} from "../../web/portal/js/season.js";

const march = Date.parse("2026-03-11T06:00:00Z");

test("a 12-month season spans years, balances days and preserves actual zeroes", () => {
  const rows = seasonRows(
    [
      { t: "2025-12-01T00:00:00Z", value: 0 },
      { t: "2025-12-01T15:00:00Z", value: 0.4 },
      { t: "2026-01-01T00:30:00+02:00", value: 0.6 },
      { t: "2024-12-15T12:00:00Z", value: 0.3 },
      { t: "2026-01-12", value: 0 },
      { t: "2026-02-26", value: null },
      { t: "2026-02-27", value: 1.1 },
      { t: "invalid", value: 0.3 },
      { t: "2026-03-11T08:00:00Z", value: 0.7 },
      { t: "2026-04-01", value: 0.9 },
    ],
    "2025-12",
    march,
  );
  assert.equal(rows.length, 12);
  assert.equal(rows.at(-1).month, "2026-11");
  assert.equal(rows[0].days, 2);
  assert.equal(rows[0].mean, 0.4);
  assert.equal(rows[0].previous, 0.3);
  assert.equal(rows[1].mean, 0);
  assert.equal(rows[1].previous, null);
  assert.equal(rows[2].mean, null);
  assert.equal(rows[3].mean, null);
  assert.equal(rows[3].status, "partial");
  assert.equal(rows[4].status, "upcoming");
  assert.equal(rows[4].mean, null);
  assert.equal(monthOffset("2024-02", -11), "2023-03");
  assert.throws(() => monthOffset("2024-13", 1));
});

test("season export keeps missing measurements blank and guards against spreadsheet formulas", () => {
  const rows = seasonRows(
    [{ t: "2026-01-03", value: -0.25 }],
    "2026-01",
    march,
  );
  const lines = seasonCSV('=SUM("a",2)\nhello', rows, "@source")
    .trimEnd()
    .split("\r\n");
  assert.equal(lines.length, 13);
  assert.match(
    lines[0],
    /field_id,month_utc,status,observed_days,mean_ndvi,prior_days,prior_mean_ndvi/,
  );
  assert.match(
    lines[1],
    /^"'=SUM\(""a"",2\) hello",2026-01,observed,1,-0.250,0,,"'@source"$/,
  );
  assert.match(lines[2], /2026-02,gap,0,,0,,"'@source"$/);
});

test("screening separates support and scouting guidance from a diagnosis", () => {
  const summary = {
    last_t: "2040-01-01T00:00:00Z",
    screening: {
      latest_day: "2026-03-07",
      status: "decline",
      confidence: "limited",
      days: 5,
      latest: 0.25,
      baseline: 0.55,
      delta: -0.3,
      threshold: 0.1,
    },
  };
  const result = screeningMessage(summary);
  assert.match(result.evidence, /2026-03-07.*0.250.*0.550.*-0.300.*0.100/);
  assert.match(result.support, /limited.*5/);
  assert.match(result.advice, /Scout/);
  for (const status of ["stale", "insufficient", "unknown"]) {
    const msg = screeningMessage({
      ...summary,
      screening: { ...summary.screening, status },
    });
    assert.doesNotMatch(msg.advice, /Scout/);
    assert.doesNotMatch(msg.title, /decline/i);
  }
  assert.match(screeningMessage({}).title, /unavailable/i);
});

test("the organization alert feed is filtered by field before truncation", () => {
  const alerts = [0, 1, 2, 3, 4].map((i) => ({
    field_id: i ? "a" : "b",
    alert_id: i,
  }));
  assert.deepEqual(
    fieldAlerts(alerts, "a").map((a) => a.alert_id),
    [1, 2, 3],
  );
});

test("unaligned sources can only be reported separately", () => {
  const series = {
    per_source: { landsat: [{ value: 0.5 }], drone: [{ value: 0.9 }] },
    merged: [{ value: 0.5 }, { value: 0.9 }],
    harmonization: [{ source: "drone", method: "none" }],
  };
  assert.deepEqual(
    reportSources(series).map((s) => s.name),
    ["drone", "landsat"],
  );
  series.harmonization[0].method = "offset_only";
  assert.equal(reportSources(series)[0].points, series.merged);
});
