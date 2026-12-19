import test from "node:test";
import assert from "node:assert/strict";
import { assessZone, rankZones, compareZones } from "../src/zoneScreen.ts";

const now = Date.parse("2026-05-30T12:00:00Z");
function sample(days, value, patch = {}) {
  return {
    product_id: "p" + days,
    acquired_at: new Date(now - days * 86400000).toISOString(),
    value,
    status: "valid",
    source: "landsat",
    source_id: "L9",
    grid_id: "G",
    gsd_m_per_px: 30,
    zone: { valid_fraction: 0.8 },
    ...patch,
  };
}
const base = [sample(20, 0.75), sample(15, 0.75), sample(10, 0.75)];
const rows = [...base, sample(4, 0.42), sample(1, 0.45)];
const assess = (observations, more = false) =>
  assessZone({ observations, more }, now);
test("persistent decline needs two distinct recent drops, each against its own baseline", () => {
  const risk = assess(rows);
  assert.equal(risk.status, "persistent");
  assert.equal(risk.latest.day, "2026-05-29");
  assert.equal(risk.previous.day, "2026-05-26");
  assert.equal(risk.latest.baseline, 0.75);
  assert.equal(risk.latest.threshold, 0.1);
  assert.equal(
    assess([...base, rows[4], { ...rows[4], product_id: "other" }]).status,
    "watch",
  );
  assert.equal(assess([...base, sample(2, 0.74)]).status, "routine");
  assert.equal(assess([...base, sample(2, 0.65)]).status, "routine");
  assert.equal(
    assess([...base, sample(2, 0.4), sample(0, 0.75)]).status,
    "routine",
  );
});
test("do not mix footprints or extrapolate from weak observations", () => {
  for (const patch of [
    { grid_id: "shifted" },
    { gsd_m_per_px: 10 },
    { source_id: "L8" },
    { zone: { valid_fraction: 0.799 } },
    { zone: null },
    { value: 1.1 },
    { status: "missing" },
    { acquired_at: "bad" },
    { acquired_at: new Date(now + 1000).toISOString() },
  ])
    assert.equal(
      assess([{ ...rows[0], ...patch }, ...rows.slice(1)]).status,
      "watch",
    );
  assert.equal(assess(rows, true).status, "partial");
  assert.equal(assess([sample(22, 0.5)]).status, "stale");
  assert.equal(
    assess([sample(62, 0.5), ...base.slice(1), rows[4]]).status,
    "insufficient",
  );
  assert.equal(
    assess([
      sample(58, 0.6),
      sample(55, 0.6),
      sample(48, 0.6),
      sample(30, 0.1),
      sample(1, 0.1),
    ]).status,
    "watch",
  );
  assert.equal(assess([]).status, "insufficient");
});
test("a noisy baseline widens the band and avoids false alarms", () => {
  const signal = assess([
    sample(20, 0.3),
    sample(15, 0.5),
    sample(10, 0.7),
    sample(1, 0.2),
  ]);
  assert.equal(signal.status, "routine");
  assert.ok(signal.latest.threshold > 0.3);
});
const zones = [0, 1, 2].map((i) => ({
  zone_id: String(i),
  name: "plot " + i,
  ring: [
    [i, 0],
    [i + 1, 0],
    [i, 1],
    [i, 0],
  ],
  archived: i === 2,
}));
test("query only active zones with a bounded date range, isolate request failures and rank by scouting priority", async () => {
  const calls = [];
  const result = await compareZones(
    "farm/a",
    zones,
    async (path, body) => {
      calls.push(path);
      const url = new URL(path, "https://example.org");
      assert.equal(url.pathname, "/api/portal/fields/farm%2Fa/observations");
      assert.equal(url.searchParams.get("kind"), "ndvi");
      assert.equal(url.searchParams.get("end"), "2026-05-30");
      assert.equal(url.searchParams.get("start"), "2026-03-10");
      if (JSON.parse(body).ring[0][0] === 0) throw Error("network");
      return {
        field_id: "farm/a",
        kind: "ndvi",
        observations: rows,
        more: false,
      };
    },
    new AbortController().signal,
    now,
  );
  assert.equal(calls.length, 2);
  assert.deepEqual(
    result.map((r) => r.risk.status),
    ["persistent", "failed"],
  );
  const ordered = rankZones(
    [
      assess(rows),
      assess([...base, rows[4]]),
      assess(base),
      assess([...base, sample(1, 0.7)]),
    ]
      .reverse()
      .map((risk, i) => ({ zone: zones[i % 2], risk })),
  );
  assert.deepEqual(
    ordered.map((r) => r.risk.status),
    ["persistent", "watch", "insufficient", "routine"],
  );
});
test("cancellation stops subsequent zones", async () => {
  const ctrl = new AbortController();
  let reads = 0;
  await assert.rejects(
    compareZones(
      "farm",
      zones,
      async () => {
        reads++;
        ctrl.abort();
        throw Error("stop");
      },
      ctrl.signal,
      now,
    ),
    { name: "AbortError" },
  );
  assert.equal(reads, 1);
});

test("two-page budget stops before a third call and never scores partial history", async () => {
  let calls = 0;
  const result = await compareZones(
    "plot",
    [zones[0]],
    async () => {
      calls++;
      return {
        field_id: "plot",
        kind: "ndvi",
        observations: rows,
        more: true,
        next_cursor: String(calls),
      };
    },
    new AbortController().signal,
    now,
  );
  assert.equal(calls, 2);
  assert.equal(result[0].risk.status, "partial");
  await assert.rejects(
    compareZones(
      "plot",
      Array(9).fill(zones[0]),
      async () => assert.fail(),
      new AbortController().signal,
      now,
    ),
    RangeError,
  );
});
