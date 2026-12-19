import type { Saved, Page } from "./history";
import { loadObservations } from "../../web/gis/client.mjs";

const dayMs = 86400000;
const utc = (ms: number) => new Date(ms).toISOString().slice(0, 10);
const age = (recent: string, earlier: string) =>
  (Date.parse(recent) - Date.parse(earlier)) / dayMs;
function median(values: number[]) {
  values.sort((a, b) => a - b);
  const mid = Math.floor(values.length / 2);
  return values.length % 2 ? values[mid] : (values[mid - 1] + values[mid]) / 2;
}
type Daily = { day: string; value: number };
// Match Geo Hub's ndvi_screen rule on each day's own preceding samples.
// Keep the previous day's evidence independent of the latest observation.
function screen(days: Daily[], index: number) {
  const current = days[index];
  if (!current) return;
  const prior = days
    .slice(index + 1)
    .filter((d) => age(current.day, d.day) <= 60)
    .map((d) => d.value);
  if (prior.length < 3) return;
  const baseline = median(prior);
  const threshold = Math.max(
    0.1,
    3 * 1.4826 * median(prior.map((v) => Math.abs(v - baseline))),
  );
  return {
    ...current,
    baseline,
    threshold,
    count: prior.length,
    drop: baseline - current.value,
  };
}
const priority = {
  persistent: 0,
  watch: 1,
  failed: 2,
  partial: 3,
  stale: 4,
  insufficient: 5,
  routine: 6,
};
type Risk = {
  status: keyof typeof priority;
  source?: string;
  resolution?: number;
  grid?: string;
  date?: string;
  latest?: ReturnType<typeof screen>;
  previous?: ReturnType<typeof screen>;
};
export function assessZone(
  page: Pick<Page, "more" | "observations">,
  now: number,
): Risk {
  if (page.more) return { status: "partial" };
  const usable = page.observations
    .filter((row) => {
      const coverage = row.zone?.valid_fraction ?? 0;
      return (
        row.status === "valid" &&
        row.source &&
        row.source !== "unknown" &&
        row.source_id?.trim() &&
        row.grid_id?.trim() &&
        Number.isFinite(row.gsd_m_per_px) &&
        row.gsd_m_per_px! > 0 &&
        row.value !== null &&
        Number.isFinite(row.value) &&
        Math.abs(row.value) <= 1 &&
        coverage >= 0.8 &&
        coverage <= 1 &&
        Date.parse(row.acquired_at) <= now
      );
    })
    .sort(
      (a, b) =>
        Date.parse(b.acquired_at) - Date.parse(a.acquired_at) ||
        a.product_id.localeCompare(b.product_id),
    );
  const anchor = usable[0];
  if (!anchor) return { status: "insufficient" };
  const series = {
    source: anchor.source_id!,
    resolution: anchor.gsd_m_per_px!,
    grid: anchor.grid_id!,
    date: utc(Date.parse(anchor.acquired_at)),
  };
  if (age(utc(now), series.date) > 21) return { status: "stale", ...series };
  const grouped = new Map<string, number[]>();
  const seen = new Set<string>();
  for (const row of usable) {
    if (
      row.source !== anchor.source ||
      row.source_id !== series.source ||
      row.grid_id !== series.grid ||
      row.gsd_m_per_px !== series.resolution ||
      seen.has(row.product_id)
    )
      continue;
    seen.add(row.product_id);
    const day = utc(Date.parse(row.acquired_at));
    const values = grouped.get(day) ?? [];
    values.push(row.value!);
    grouped.set(day, values);
  }
  const days = Array.from(grouped, ([day, values]) => ({
    day,
    value: median(values),
  }));
  const latest = screen(days, 0);
  if (!latest) return { status: "insufficient", ...series };
  const previous =
    days[1] && age(utc(now), days[1].day) <= 21 ? screen(days, 1) : undefined;
  const status =
    latest.drop <= latest.threshold
      ? "routine"
      : previous && previous.drop > previous.threshold
        ? "persistent"
        : "watch";
  return { status, ...series, latest, previous };
}
export type Comparison = { zone: Saved; risk: Risk };
export function rankZones(results: Comparison[]) {
  return results
    .slice()
    .sort(
      (a, b) =>
        priority[a.risk.status] - priority[b.risk.status] ||
        (b.risk.latest?.drop ?? 0) - (a.risk.latest?.drop ?? 0) ||
        a.zone.name.localeCompare(b.zone.name),
    );
}
export const batchSize = 8;
export async function compareZones(
  field: string,
  zones: Saved[],
  read: (path: string, body?: string) => Promise<Page>,
  signal: AbortSignal,
  now = Date.now(),
) {
  const results: Comparison[] = [];
  const active = zones.filter((z) => !z.archived);
  if (active.length > batchSize)
    throw RangeError("Choose one batch at a time.");
  // One zone at a time. Two pages cover at most 64 acquisitions per zone.
  for (const zone of active) {
    signal.throwIfAborted();
    try {
      const { page } = await loadObservations(
        {
          field,
          kind: "ndvi",
          start: utc(now - 81 * dayMs),
          end: utc(now),
          zone: zone.ring,
        },
        2,
        (path, body) => {
          signal.throwIfAborted();
          return read(path, body);
        },
      );
      results.push({ zone, risk: assessZone(page, now) });
    } catch {
      results.push({ zone, risk: { status: "failed" } });
    }
    signal.throwIfAborted();
  }
  return rankZones(results);
}
