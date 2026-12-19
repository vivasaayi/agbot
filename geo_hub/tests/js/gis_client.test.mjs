import test from "node:test";
import assert from "node:assert/strict";
import {
  catalogTileTemplate,
  changeTileTemplate,
  explorerPin,
  parseCoordinates,
  atlasLink,
} from "../../web/gis/client.mjs";

test("all GIS clients encode IDs and preserve the XYZ placeholders", () => {
  assert.equal(
    catalogTileTemplate("scene:1/a"),
    "/api/catalog/products/scene%3A1%2Fa/tiles/{z}/{x}/{y}.png",
  );
  assert.equal(
    changeTileTemplate("field ?", "current", "ref/2"),
    "/api/portal/fields/field%20%3F/change/current/ref%2F2/{z}/{x}/{y}.png",
  );
  assert.equal(
    atlasLink("field & ?"),
    "/workspace/atlas/?field=field%20%26%20%3F",
  );
});
test("the public pin handoff carries only coordinates and rejects malformed positions", () => {
  const link = explorerPin({ lat: 12.5, lon: -99.125, field: "private" });
  assert.equal(link, "/#point=12.500000%2C-99.125000");
  assert.deepEqual(
    parseCoordinates(new URLSearchParams(link.slice(2)).get("point")),
    { lat: 12.5, lon: -99.125 },
  );
  assert.throws(() => explorerPin({ lat: 91, lon: 0 }));
});

import {
  observationRequest,
  loadObservations,
  observationLayers,
  layerLabel,
} from "../../web/gis/client.mjs";
const query = {
  field: "alpha /east",
  kind: "lst",
  source: "landsat",
  point: [-93, 40],
  start: "2025-02-01",
};
const page = (id, next_cursor) => ({
  field_id: query.field,
  kind: query.kind,
  observations: [{ product_id: id }],
  fusion: { daily: [id] },
  screening: [{ source_id: id }],
  more: !!next_cursor,
  next_cursor,
});
test("point requests use WGS84 coordinates, encode identifiers and prefer cursors to offsets", () => {
  const { path, body } = observationRequest(query, {
    cursor: "a?b=&/+",
    offset: 32,
  });
  const url = new URL(path, "https://example.test");
  assert.equal(url.pathname, "/api/portal/fields/alpha%20%2Feast/observations");
  assert.deepEqual(Object.fromEntries(url.searchParams), {
    kind: "lst",
    source: "landsat",
    start: "2025-02-01",
    latitude: "40",
    longitude: "-93",
    cursor: "a?b=&/+",
  });
  assert.equal(body, undefined);
  assert.equal(observationLayers.lst.unit, "K");
  assert.equal(observationLayers.ndvi.unit, "1");
  assert.equal(layerLabel("lst"), "LST · Temperature · K");
  assert.equal(layerLabel("sim_elevation"), "sim_elevation");
});
test("zone request closes open rings once and rejects ambiguous samples before dispatch", () => {
  const zone = [
    [1, 2],
    [1, 3],
    [3, 2],
  ];
  const area = { field: "east", kind: "ndvi", zone };
  const { body, path } = observationRequest(area);
  assert.deepEqual(JSON.parse(body), { ring: [...zone, zone[0]] });
  assert.equal(
    observationRequest({ ...area, zone: [...zone, zone[0]] }).body,
    body,
  );
  assert.equal(zone.length, 3);
  assert.doesNotMatch(path, /latitude|longitude/);
  for (const invalid of [
    { zone },
    { kind: "rgb" },
    { point: [40, 95] },
    { point: [NaN, 0] },
    { end: "2024-12-01" },
    { start: "2026-02-29" },
    { field: ".." },
  ]) {
    assert.throws(
      () => observationRequest({ ...query, ...invalid }),
      RangeError,
    );
  }
});
test("a single page preserves server analytics, appending invalidates partial results", async () => {
  const seen = [];
  const read = async (path) => {
    seen.push(path);
    return seen.length === 1 ? page("one", "opaque") : page("two");
  };
  const first = await loadObservations(query, 1, read);
  assert.deepEqual(first.page.fusion.daily, ["one"]);
  const both = await loadObservations(query, 2, read, first);
  assert.equal(seen.length, 2);
  assert.match(seen[1], /cursor=opaque/);
  assert.deepEqual(
    both.page.observations.map((r) => r.product_id),
    ["one", "two"],
  );
  assert.equal(both.page.fusion, undefined);
  assert.equal(both.page.screening, undefined);
  assert.deepEqual(first.page.fusion.daily, ["one"]);
  const moved = await loadObservations(
    { ...query, point: [0, 0] },
    2,
    read,
    first,
  );
  assert.doesNotMatch(seen[2], /cursor=opaque/);
  assert.deepEqual(
    moved.page.observations.map((r) => r.product_id),
    ["two"],
  );
});
test("legacy offset pagination, ownership mismatch and cursor nonprogress are handled", async () => {
  const calls = [];
  const result = await loadObservations(query, 4, async (path) => {
    calls.push(path);
    return calls.length === 1 ? { ...page("one"), more: true } : page("two");
  });
  assert.equal(calls.length, 2);
  assert.match(calls[1], /offset=1/);
  assert.equal(result.page.more, false);
  await assert.rejects(
    loadObservations(query, 1, async () => ({
      ...page("one"),
      field_id: "other",
    })),
    /match/,
  );
  await assert.rejects(
    loadObservations(query, 2, async () => page("one", "repeat")),
    /cursor/,
  );
});
test("wrong pin results are rejected even when field and layer match", async () => {
  await assert.rejects(
    loadObservations(query, 1, async () => ({ ...page("one"), point: [0, 0] })),
    /match/,
  );
});

test("reselecting a pixel preserves the viewport anchor until the boundary changes", async () => {
  let east = 1;
  const read = async () => ({ ...page("one"), boundary: { east } });
  const first = await loadObservations(query, 1, read);
  const moved = await loadObservations(
    { ...query, point: [1, 2] },
    1,
    read,
    first,
  );
  assert.strictEqual(moved.page.boundary, first.page.boundary);
  east = 2;
  const revised = await loadObservations(
    { ...query, point: [2, 3] },
    1,
    read,
    moved,
  );
  assert.equal(revised.page.boundary.east, 2);
});

import { atlasPin, readAtlasPin } from "../../web/gis/client.mjs";

test("private pin is field-bound and coordinates stay in the fragment", () => {
  const field = "north & east";
  const href = atlasPin(field, { lat: 0.000012345, lon: -87.2 });
  const url = new URL(href, "https://example.org");
  assert.equal(url.searchParams.get("field"), field);
  assert.equal(url.searchParams.size, 1);
  assert.deepEqual(readAtlasPin(url, field), [-87.2, 0.000012345]);
  assert.equal(readAtlasPin(url, "south"), undefined);
  assert.throws(() => atlasPin("", { lat: 0, lon: 1 }));
  assert.throws(() => atlasPin(field, { lat: NaN, lon: 1 }));
});

test("reject malformed or ambiguous pins without selecting the origin", () => {
  const url = new URL("https://example.org/?field=a");
  for (const hash of [
    "",
    "#point=,",
    "#point=1,181",
    "#point=2,3&point=0,0",
    "#point=0x50,1",
  ]) {
    url.hash = hash;
    assert.equal(readAtlasPin(url, "a"), undefined);
  }
  url.hash = "#point=0,0";
  assert.deepEqual(readAtlasPin(url, "a"), [0, 0]);
  url.search = "?field=a&field=b";
  assert.equal(readAtlasPin(url, "a"), undefined);
});
