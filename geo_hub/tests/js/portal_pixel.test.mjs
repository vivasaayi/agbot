import test from "node:test";
import assert from "node:assert/strict";
import { inspectPixels, pixelMessage } from "../../web/portal/js/pixel.js";

const summary = (page) =>
  pixelMessage(page, Date.parse("2026-01-14T12:00:00Z"));
const sample = {
  status: "valid",
  value: 0,
  acquired_at: "2026-01-10T23:00:00-02:00",
  source: "landsat",
  source_id: "L8",
  grid_id: "grid-1",
};
const signal = {
  status: "decline",
  latest_day: "2026-01-11",
  days: 5,
  confidence: "limited",
  delta: -0.25,
  threshold: 0.12,
};
const screen = { source_id: "L8", grid_id: "grid-1", signal };

test("pixel summary keeps zero, excludes future, invalid and masked readings and uses UTC", () => {
  const message = summary({
    observations: [
      { ...sample, value: 0.8, acquired_at: "2026-01-09T00:00:00Z" },
      { ...sample, value: 1.2, acquired_at: "2026-01-13T00:00:00Z" },
      { ...sample, status: "masked", acquired_at: "2026-01-12T00:00:00Z" },
      { ...sample, acquired_at: "2099-01-11T00:00:00Z" },
      sample,
    ],
    screening: [screen],
  });
  assert.match(message, /0\.000/);
  assert.match(message, /2026-01-11/);
  assert.match(message, /-0\.250/);
  assert.match(message, /5 observed days/);
  assert.match(message, /[Ss]cout/);
});

test("never assign a trend across sensors, grids, dates or incomplete pages", () => {
  for (const other of [
    { ...screen, source_id: "L9" },
    { ...screen, grid_id: "grid-2" },
    { ...screen, signal: { ...signal, latest_day: "2026-01-10" } },
  ]) {
    assert.doesNotMatch(
      summary({ observations: [sample], screening: [other] }),
      /decline/i,
    );
  }
  assert.match(
    summary({ observations: [sample], screening: [screen], more: true }),
    /partial/i,
  );
  assert.match(
    summary({ observations: [{ ...sample, value: null }] }),
    /no usable/i,
  );
  assert.match(
    summary({
      observations: [sample],
      screening: [{ ...screen, signal: { ...signal, status: "stale" } }],
    }),
    /21 days/,
  );
});

test("changing or clearing pins cancels older work and suppresses late responses", async () => {
  const panel = { textContent: "" };
  const pending = [];
  const inspector = inspectPixels(
    panel,
    (point, signal) =>
      new Promise((resolve, reject) =>
        pending.push({ resolve, reject, signal }),
      ),
  );
  const old = inspector.select([1, 1]);
  const recent = inspector.select([2, 2]);
  assert.ok(pending[0].signal.aborted);
  pending[1].reject({ status: 403 });
  await recent;
  assert.match(panel.textContent, /access/i);
  pending[0].resolve({ observations: [sample] });
  await old;
  assert.match(panel.textContent, /access/i);
  const last = inspector.select([3, 3]);
  inspector.clear();
  pending[2].reject({ offline: true });
  await last;
  assert.equal(panel.textContent, "");
});
