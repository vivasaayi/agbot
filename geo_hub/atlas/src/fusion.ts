import type { Observation } from "./history";
type Series = {
  source: string;
  id: string;
  grid: string;
  resolution: number;
  days: Map<string, Observation[]>;
};
function median(values: number[]) {
  const sorted = values.slice().sort((a, b) => a - b);
  return (
    (sorted[Math.floor((sorted.length - 1) / 2)] +
      sorted[Math.floor(sorted.length / 2)]) /
    2
  );
}
const reading = (rows: Observation[]) => median(rows.map((r) => r.value!));
const mae = (errors: number[]) =>
  errors.reduce((s, x) => s + Math.abs(x), 0) / errors.length;
function fit(reference: Series, series: Series) {
  const differences: number[] = [];
  if (
    series.grid === reference.grid &&
    series.resolution === reference.resolution
  ) {
    for (const [date, rows] of series.days) {
      const target = reference.days.get(date);
      if (target) differences.push(reading(target) - reading(rows));
    }
  }
  const pairs = differences.length;
  const offset = pairs >= 3 ? median(differences) : null;
  const rawError = pairs ? mae(differences) : null;
  // Refit without the tested date. Repeated acquisitions on one day never
  // count as independent evidence. Leave out unstable corrections entirely.
  // A single sort lets each leave-one-out median skip the removed index.
  const sorted = differences.slice().sort((a, b) => a - b);
  const heldOutError =
    offset === null
      ? null
      : mae(
          sorted.map((difference, i) => {
            const at = (j: number) => sorted[j >= i ? j + 1 : j];
            const mid = (pairs - 2) / 2;
            return difference - (at(Math.floor(mid)) + at(Math.ceil(mid))) / 2;
          }),
        );
  const accepted =
    heldOutError !== null &&
    rawError !== null &&
    (heldOutError < rawError || rawError === 0);
  return {
    source: series.id,
    grid: series.grid,
    resolution: series.resolution,
    pairs,
    offset,
    rawError,
    heldOutError,
    accepted,
  };
}

export function fuse(rows: Observation[]) {
  const groups = new Map<string, Series>();
  for (const row of rows) {
    const resolution = row.gsd_m_per_px,
      id = row.source_id;
    if (
      !id ||
      !row.grid_id ||
      !resolution ||
      !Number.isFinite(resolution) ||
      !Number.isFinite(Date.parse(row.acquired_at)) ||
      resolution <= 0 ||
      row.source === "unknown" ||
      row.status !== "valid" ||
      !Number.isFinite(row.value) ||
      (row.zone && (row.zone.valid_fraction ?? 0) < 0.8)
    )
      continue;
    const key = JSON.stringify([id, resolution, row.grid_id]);
    const series: Series = groups.get(key) ?? {
      source: row.source,
      id,
      grid: row.grid_id,
      resolution,
      days: new Map(),
    };
    const day = new Date(row.acquired_at).toISOString().slice(0, 10);
    const observations = series.days.get(day) ?? [];
    observations.push(row);
    series.days.set(day, observations);
    groups.set(key, series);
  }
  const priority = (s: Series) =>
    s.source === "hls" ? 0 : s.source === "landsat" ? 1 : 2;
  // Match the service's deterministic tie breaks regardless of input order.
  const compare = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);
  const [reference, ...others] = [...groups.values()].sort(
    (a, b) =>
      priority(a) - priority(b) ||
      b.days.size - a.days.size ||
      compare(a.id, b.id) ||
      compare(a.grid, b.grid) ||
      a.resolution - b.resolution,
  );
  const fits = others.map((s) => fit(reference, s));
  const byDay = new Map<string, { value: number; products: string[] }[]>();
  function add(series: Series, offset: number) {
    for (const [day, items] of series.days) {
      const entries = byDay.get(day) ?? [];
      entries.push({
        value: reading(items) + offset,
        products: items.map((r) => r.product_id),
      });
      byDay.set(day, entries);
    }
  }
  if (fits.some((f) => f.accepted)) {
    add(reference, 0);
    fits.forEach((f, i) => {
      if (f.accepted) add(others[i], f.offset!);
    });
  }
  const daily = [...byDay.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([day, entries]) => ({
      day,
      value: median(entries.map((e) => e.value)),
      products: entries.flatMap((e) => e.products),
    }));
  return {
    version: 1 as const,
    reference: reference?.id,
    grid: reference?.grid,
    resolution: reference?.resolution,
    fits,
    daily,
  };
}

// The API fit is authoritative for its own sample. Dates from multiple pages
// need one joint fit across the displayed products, never averaged offsets.
export function fusionForSelection(
  rows: Observation[],
  server?: import("../../web/gis/observations").Fusion | null,
) {
  const local = fuse(rows);
  // Matching IDs alone cannot establish that a fit was computed for this
  // pixel. A previous pin often has exactly the same products and dates.
  if (server?.version === 1 && matchesEvidence(server, local))
    return { engine: "server", evidence: server };
  return { engine: "browser", evidence: local };
}

function matchesEvidence(
  server: import("../../web/gis/observations").Fusion,
  local: ReturnType<typeof fuse>,
) {
  const near = (a: number | null, b: number | null) =>
    a === b ||
    (a != null && b != null && Number.isFinite(a) && Math.abs(a - b) < 1e-9);
  return (
    (server.reference ?? undefined) === local.reference &&
    (server.grid ?? undefined) === local.grid &&
    (server.resolution ?? undefined) === local.resolution &&
    Array.isArray(server.fits) &&
    server.fits.length === local.fits.length &&
    server.fits.every((f, i) => {
      const expected = local.fits[i];
      return (
        f.source === expected.source &&
        f.grid === expected.grid &&
        f.resolution === expected.resolution &&
        f.accepted === expected.accepted &&
        f.pairs === expected.pairs &&
        near(f.offset, expected.offset) &&
        near(f.rawError, expected.rawError) &&
        near(f.heldOutError, expected.heldOutError)
      );
    }) &&
    Array.isArray(server.daily) &&
    server.daily.length === local.daily.length &&
    server.daily.every((day, i) => {
      const expected = local.daily[i];
      const products = new Set(day.products);
      return (
        day.day === expected.day &&
        near(day.value, expected.value) &&
        products.size === day.products.length &&
        products.size === expected.products.length &&
        expected.products.every((id) => products.has(id))
      );
    })
  );
}
