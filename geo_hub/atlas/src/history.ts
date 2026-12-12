import type { Polygon, MultiPolygon } from "geojson";
export type Point = [number, number];
export type Field = {
  field_id: string;
  name: string;
  crop: string | null;
  season: string | null;
};
export type Observation = {
  zone?: {
    total_pixels: number;
    valid_pixels: number;
    valid_fraction: number | null;
    mean: number | null;
    median: number | null;
    p10: number | null;
    p90: number | null;
  };
  product_id: string;
  scene_id: string | null;
  source: string;
  source_id: string | null;
  season_id: string | null;
  acquired_at: string;
  grid_id: string | null;
  gsd_m_per_px: number | null;
  confidence: number | null;
  status: string;
  value: number | null;
};
export type Page = {
  change: { colors: number[][]; domain: number[] };
  area_ha: number | null;
  boundary: unknown;
  sources: string[];
  domain: number[];
  colors: number[][];
  observations: Observation[];
  more: boolean;
};
function validPolygon(rings: unknown): boolean {
  return (
    Array.isArray(rings) &&
    rings.length > 0 &&
    rings.every(
      (ring) =>
        Array.isArray(ring) &&
        ring.length >= 4 &&
        ring.every(
          (p) =>
            Array.isArray(p) &&
            Number.isFinite(p[0]) &&
            Math.abs(p[0]) <= 180 &&
            Number.isFinite(p[1]) &&
            Math.abs(p[1]) <= 90,
        ) &&
        ring[0][0] === ring.at(-1)[0] &&
        ring[0][1] === ring.at(-1)[1],
    )
  );
}
export function geometry(raw: unknown): Polygon | MultiPolygon | null {
  if (!raw || typeof raw !== "object") return null;
  if ("geometry" in raw) return geometry(raw.geometry);
  if (!("coordinates" in raw) || !Array.isArray(raw.coordinates)) return null;
  if ("type" in raw) {
    if (raw.type === "Polygon" && validPolygon(raw.coordinates))
      return raw as Polygon;
    if (
      raw.type === "MultiPolygon" &&
      raw.coordinates.length &&
      raw.coordinates.every(validPolygon)
    )
      return raw as MultiPolygon;
    return null;
  }
  const ring = raw.coordinates.map((p) => [p?.longitude, p?.latitude]);
  if (ring.length < 3 || !ring.flat().every(Number.isFinite)) return null;
  if (!ring[0].every((v, i) => v === ring.at(-1)?.[i])) ring.push(ring[0]);
  return validPolygon([ring]) ? { type: "Polygon", coordinates: [ring] } : null;
}
export function timeline(
  rows: Observation[],
  source: string,
  start: string,
  end: string,
) {
  return Array.from(new Map(rows.map((r) => [r.product_id, r])).values())
    .filter((r) => {
      if (!Number.isFinite(Date.parse(r.acquired_at))) return false;
      const date = new Date(r.acquired_at).toISOString().slice(0, 10);
      return (
        (!source || r.source === source) &&
        (!start || date >= start) &&
        (!end || date <= end)
      );
    })
    .sort((a, b) => Date.parse(a.acquired_at) - Date.parse(b.acquired_at));
}
export function position(rows: Observation[], row: Observation) {
  const start = Date.parse(rows[0].acquired_at),
    span = Date.parse(rows.at(-1)!.acquired_at) - start;
  return span ? (Date.parse(row.acquired_at) - start) / span : 0.5;
}
export function portalToken() {
  try {
    return localStorage.getItem("agbot_portal_token");
  } catch {
    return null;
  }
}
function headers() {
  const token = portalToken();
  return token
    ? { Authorization: "Bearer " + token }
    : ({} as Record<string, string>);
}
export async function request<T>(
  path: string,
  signal: AbortSignal,
  body?: string,
  method = body ? "POST" : "GET",
): Promise<T> {
  const res = await fetch(path, {
    headers: body
      ? { ...headers(), "Content-Type": "application/json" }
      : headers(),
    method,
    body,
    signal,
    cache: "no-store",
    redirect: "error",
  });
  if (res.status === 401)
    throw Error("Sign in through the farmer portal to open this workspace.");
  if ((res.status === 409 || res.status === 422) && path.includes("/zones"))
    throw Error(await res.text());
  if (res.status === 422)
    throw Error(
      body
        ? "Keep the zone inside the field. Check for overlapping corners, crossing edges or holes."
        : "Select a point inside the field boundary.",
    );
  if (!res.ok)
    throw Error("Could not load field data (HTTP " + res.status + ").");
  return res.json();
}
