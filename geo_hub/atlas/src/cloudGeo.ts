import type { Polygon, MultiPolygon, Position } from "geojson";
import type { Point } from "./history";

type FieldShape = Polygon | MultiPolygon;

// Local planar field boundaries. Exclude edges, including hole edges, and
// decline antimeridian crossings rather than selecting the complementary area.
function inside(point: Point, shape: FieldShape) {
  const [x, y] = point;
  const polygons =
    shape.type === "Polygon" ? [shape.coordinates] : shape.coordinates;
  return polygons.some((rings) =>
    rings.every((ring: Position[], index) => {
      let insideRing = false;
      for (let i = 1; i < ring.length; i++) {
        const [ax, ay] = ring[i - 1],
          [bx, by] = ring[i];
        if (Math.abs(ax - bx) > 180) return false;
        if (
          (bx - ax) * (y - ay) === (by - ay) * (x - ax) &&
          x >= Math.min(ax, bx) &&
          x <= Math.max(ax, bx) &&
          y >= Math.min(ay, by) &&
          y <= Math.max(ay, by)
        )
          return false;
        if (ay > y !== by > y && x < ax + ((y - ay) * (bx - ax)) / (by - ay))
          insideRing = !insideRing;
      }
      return index === 0 ? insideRing : !insideRing;
    }),
  );
}

export function referenceScan(
  raw: unknown,
  fieldId: string,
  hash: string,
  shape: FieldShape | null,
) {
  if (!shape) throw Error("Wait for a valid field boundary.");
  if (!raw || typeof raw !== "object")
    throw Error("Expected a georeference JSON object.");
  const sidecar = raw as Record<string, unknown>;
  if (sidecar.version !== 1 || sidecar.frame !== "local-enu-yaw")
    throw Error(
      "Use version 1 local-enu-yaw metadata for levelled, metre-scale XYZ.",
    );
  if (!fieldId || sidecar.field_id !== fieldId)
    throw Error("Scan belongs to a different field.");
  if (!/^[a-f0-9]{64}$/.test(hash) || sidecar.pcd_sha256 !== hash)
    throw Error("PCD checksum does not match the sidecar.");
  const {
    origin,
    yaw_deg: yaw,
    ellipsoid_height_m: height,
    acquired_at: time,
  } = sidecar;
  if (
    typeof time !== "string" ||
    !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z$/.test(time) ||
    !Number.isFinite(Date.parse(time)) ||
    new Date(time).toISOString().slice(0, 19) !== time.slice(0, 19)
  )
    throw Error("Use a valid UTC scan timestamp ending in Z.");
  if (
    typeof yaw !== "number" ||
    !(yaw >= 0 && yaw < 360) ||
    typeof height !== "number" ||
    !Number.isFinite(height)
  )
    throw Error(
      "Specify clockwise yaw in [0, 360) and WGS84 ellipsoid height in metres.",
    );
  if (
    !Array.isArray(origin) ||
    origin.length !== 2 ||
    !origin.every(Number.isFinite) ||
    Math.abs(origin[0]) > 180 ||
    Math.abs(origin[1]) > 80 ||
    !inside(origin as Point, shape)
  )
    throw Error(
      "Choose an in-field scan origin [longitude, latitude] within 80° of the equator.",
    );
  return { origin: origin as Point, yaw, height, time, shape };
}

export function sampleScan(
  ref: ReturnType<typeof referenceScan>,
  points: Float32Array,
  pin: Point,
) {
  if (!inside(pin, ref.shape)) return null;
  const [lon, lat] = ref.origin;
  // Local first-order WGS84 curvature at the survey origin.
  const rad = Math.PI / 180,
    phi = lat * rad,
    angle = ref.yaw * rad;
  const e2 = 0.00669437999014,
    s = 1 - e2 * Math.sin(phi) ** 2;
  const eastScale = (rad * Math.cos(phi) * 6378137) / Math.sqrt(s);
  const northScale = (rad * 6378137 * (1 - e2)) / s ** 1.5;
  const east = (pin[0] - lon) * eastScale,
    north = (pin[1] - lat) * northScale;
  if (Math.hypot(east, north) > 500) return null;
  // +X east, +Y north at yaw zero. Invert the clockwise survey rotation.
  const cos = Math.cos(angle),
    sin = Math.sin(angle);
  const x = east * cos - north * sin,
    y = east * sin + north * cos;
  let nearest = -1,
    best = Infinity;
  for (let i = 0; i < points.length; i += 3) {
    const d = (points[i] - x) ** 2 + (points[i + 1] - y) ** 2;
    if (d <= 1 && d < best && points[i] ** 2 + points[i + 1] ** 2 <= 500 ** 2) {
      nearest = i;
      best = d;
    }
  }
  if (nearest < 0) return null;
  const rx = points[nearest],
    ry = points[nearest + 1];
  const hit: Point = [
    lon + (rx * cos + ry * sin) / eastScale,
    lat + (ry * cos - rx * sin) / northScale,
  ];
  if (!inside(hit, ref.shape)) return null;
  return {
    height: ref.height + points[nearest + 2],
    distance: Math.sqrt(best),
  };
}

// Compare raw values at the current pin only. Horizontal proximity to a
// measured return is checked separately by sampleScan.
export function droneAtScan(
  rows: import("./history").Observation[],
  time: string,
) {
  const t = Date.parse(time);
  let nearest:
    { minutes: number; row: import("./history").Observation } | undefined;
  for (const row of rows) {
    if (
      row.source !== "drone" ||
      !row.source_id ||
      !row.grid_id ||
      !Number.isFinite(row.gsd_m_per_px) ||
      row.gsd_m_per_px! <= 0 ||
      row.zone ||
      row.status !== "valid" ||
      !Number.isFinite(row.value)
    )
      continue;
    const minutes = Math.abs(Date.parse(row.acquired_at) - t) / 60000;
    if (minutes <= 60 && (!nearest || minutes < nearest.minutes))
      nearest = { minutes, row };
  }
  return nearest;
}
