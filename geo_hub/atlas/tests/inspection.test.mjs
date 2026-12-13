import test from "node:test";
import assert from "node:assert/strict";
import { playbackFrames, activeZones } from "../src/history.ts";
import { parseCloud, maxPoints } from "../src/cloud.ts";

test("comparison playback skips the fixed reference in filtered acquisition order", () => {
  const rows = ["c", "b", "a"].map((product_id) => ({ product_id }));
  assert.deepEqual(playbackFrames(rows), ["c", "b", "a"]);
  assert.deepEqual(playbackFrames(rows, "b"), ["c", "a"]);
  assert.deepEqual(playbackFrames(rows.slice(0, 1), "c"), []);
});

test("zone overlays exclude archived and invalid rings without mutating the selection", () => {
  const ring = [
    [0, 0],
    [1, 0],
    [1, 1],
    [0, 0],
  ];
  const active = { ring, archived: false };
  assert.deepEqual(
    activeZones([
      active,
      { ring, archived: true },
      { ring: ring.slice(1), archived: false },
      {
        ring: [
          [0, 0],
          [199, 0],
          [1, 1],
          [0, 0],
        ],
        archived: false,
      },
    ]),
    [active],
  );
  assert.equal(ring.length, 4);
});

const sample = `# .PCD v0.7 - Point Cloud Data file format
VERSION 0.7
FIELDS x y z
SIZE 4 4 4
TYPE F F F
COUNT 1 1 1
WIDTH 2
HEIGHT 1
VIEWPOINT 0 0 0 1 0 0 0
POINTS 2
DATA ascii
-1.250 2.000 0.000
0.000 3.000 0.000`;
test("reads lidar_mapper planar PCD without inventing a height", () => {
  const cloud = parseCloud(sample.replaceAll("\n", "\r\n"));
  assert.deepEqual([...cloud], [-1.25, 2, 0, 0, 3, 0]);
  assert.equal(parseCloud(sample + "\n")[5], 0);
});
test("rejects unsupported layouts, invalid coordinates, unbounded and incomplete scans", () => {
  for (const invalid of [
    sample.replace("TYPE F", "TYPE I"),
    sample.replace("x y", "y x"),
    sample.replace("ascii", "binary"),
    sample.replace("POINTS 2", "POINTS " + (maxPoints + 1)),
    sample.replace("WIDTH 2", "WIDTH 1"),
    sample.replace("2.000", "NaN"),
    sample.replace("2.000", "1e70"),
    sample.replace("2.000", "0x1"),
    sample.replace("2.000", ""),
    sample + "\n1 1 1",
    sample.slice(0, sample.lastIndexOf("\n")),
  ])
    assert.throws(() => parseCloud(invalid));
});
