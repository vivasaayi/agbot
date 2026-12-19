import type { Observation } from "../../web/gis/observations";

function usable(row: Observation) {
  const coverage = row.zone?.valid_fraction ?? 0;
  return (
    row.status === "valid" &&
    Number.isFinite(row.value) &&
    Number.isFinite(Date.parse(row.acquired_at)) &&
    row.source &&
    row.source !== "unknown" &&
    row.source_id?.trim() &&
    row.grid_id?.trim() &&
    Number.isFinite(row.gsd_m_per_px) &&
    row.gsd_m_per_px! > 0 &&
    (!row.zone || (coverage >= 0.8 && coverage <= 1))
  );
}

function median(values: number[]) {
  values.sort((a, b) => a - b);
  const mid = Math.floor(values.length / 2);
  return values.length % 2 ? values[mid] : (values[mid - 1] + values[mid]) / 2;
}

const day = (d: Date) => d.toISOString().slice(0, 10);

function summarize(days: Map<string, number[]>, through: Date) {
  const end = day(through);
  const first = new Date(through);
  first.setUTCDate(first.getUTCDate() - 29);
  const start = day(first);
  const values = [];
  for (const [date, readings] of days) {
    if (date >= start && date <= end) values.push(median(readings));
  }
  return {
    start,
    end,
    days: values.length,
    median: values.length >= 2 ? median(values) : null,
  };
}

// Anchor both windows to the latest usable acquisition in the filtered history.
// Never substitute an older sensor simply because its history is longer.
export function compareSeasons(rows: Observation[]) {
  const samples = rows.filter(usable);
  if (!samples.length) return null;
  const latest = samples.reduce((a, b) => {
    const diff = Date.parse(b.acquired_at) - Date.parse(a.acquired_at);
    return diff > 0 || (diff === 0 && b.product_id < a.product_id) ? b : a;
  });
  const days = new Map<string, number[]>();
  const seen = new Set<string>();
  for (const r of samples) {
    if (
      r.source !== latest.source ||
      r.source_id !== latest.source_id ||
      r.grid_id !== latest.grid_id ||
      r.gsd_m_per_px !== latest.gsd_m_per_px ||
      Boolean(r.zone) !== Boolean(latest.zone) ||
      seen.has(r.product_id)
    )
      continue;
    seen.add(r.product_id);
    const date = day(new Date(r.acquired_at));
    const readings = days.get(date) ?? [];
    readings.push(r.value!);
    days.set(date, readings);
  }
  const end = new Date(latest.acquired_at);
  // Derive each anniversary independently so 29 February returns in
  // leap years after clipping to 28 February in the intervening years.
  const windows = Array.from({ length: 5 }, (_, years) => {
    const through = new Date(end);
    through.setUTCFullYear(end.getUTCFullYear() - years);
    if (through.getUTCMonth() !== end.getUTCMonth()) through.setUTCDate(0);
    return summarize(days, through);
  });
  const [current, previous] = windows;
  const delta =
    current.median != null && previous.median != null
      ? current.median - previous.median
      : null;
  return {
    source: latest.source_id!,
    resolution: latest.gsd_m_per_px!,
    grid: latest.grid_id!,
    zone: Boolean(latest.zone),
    windows,
    current,
    previous,
    delta,
  };
}
