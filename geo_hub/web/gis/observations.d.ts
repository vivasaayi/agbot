// Coordinates use GeoJSON [longitude, latitude] in WGS84.
export type Point = [number, number];
export type LayerKind = keyof typeof import("./client.mjs").observationLayers;
export type ObservationQuery = {
  field: string;
  kind: LayerKind;
  source?: string;
  start?: string;
  end?: string;
  point?: Point;
  zone?: Point[];
};
export type ObservationHistory = {
  key: string;
  pageCount: number;
  page: Page;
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
export type Fusion = {
  version: 1;
  reference?: string | null;
  grid?: string | null;
  resolution?: number | null;
  daily: { day: string; value: number; products: string[] }[];
  fits: {
    source: string;
    grid: string;
    resolution: number;
    pairs: number;
    offset: number | null;
    rawError: number | null;
    heldOutError: number | null;
    accepted: boolean;
  }[];
};
export type Page = {
  field_id: string;
  kind: LayerKind;
  point?: Point | null;
  next_cursor?: string | null;
  fusion?: Fusion | null;
  screening?: {
    source_id: string;
    grid_id: string;
    signal: {
      status: "decline" | "increase" | "stable" | "stale" | "insufficient";
      latest_day: string | null;
      confidence: string;
      days: number;
      delta: number | null;
      threshold: number | null;
    };
  }[];
  change: { colors: number[][]; domain: number[] };
  area_ha: number | null;
  boundary: unknown;
  sources: string[];
  domain: number[];
  colors: number[][];
  observations: Observation[];
  more: boolean;
};
