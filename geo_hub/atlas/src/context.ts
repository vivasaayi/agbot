import type { Observation } from "./history";
export type Sample = {
  at: string;
  source: string;
  metric: "soil" | "temperature" | "rain";
  value: number;
  issued?: string | null;
};
type Pair = {
  day: string;
  x: number;
  y: number;
  at: string;
  captured: string;
  issued?: string | null;
};
const hour = 3600000;
function pearson(pairs: Pair[]) {
  if (pairs.length < 5) return null;
  const mx = pairs.reduce((s, p) => s + p.x, 0) / pairs.length;
  const my = pairs.reduce((s, p) => s + p.y, 0) / pairs.length;
  let cross = 0,
    xx = 0,
    yy = 0;
  for (const { x, y } of pairs) {
    cross += (x - mx) * (y - my);
    xx += (x - mx) ** 2;
    yy += (y - my) ** 2;
  }
  return xx < 1e-12 || yy < 1e-12
    ? null
    : Math.min(1, Math.max(-1, cross / Math.sqrt(xx * yy)));
}

// One nearest pair per UTC day per station. Never infer spatial co-location.
export function correlate(
  rows: Observation[],
  active: Observation,
  samples: Sample[],
) {
  const hours = new Map<number, Sample[]>();
  for (const s of samples) {
    const t = Date.parse(s.at);
    if (!Number.isFinite(t) || !Number.isFinite(s.value)) continue;
    const key = Math.floor(t / hour);
    if (!hours.has(key)) hours.set(key, []);
    hours.get(key)!.push(s);
  }
  const groups = new Map<
    string,
    { source: string; metric: Sample["metric"]; days: Map<string, Pair> }
  >();
  for (const row of rows) {
    const t = Date.parse(row.acquired_at);
    if (
      !row.source_id ||
      row.source === "unknown" ||
      row.source !== active.source ||
      row.source_id !== active.source_id ||
      !row.grid_id ||
      row.grid_id !== active.grid_id ||
      !(row.gsd_m_per_px! > 0) ||
      row.gsd_m_per_px !== active.gsd_m_per_px ||
      row.status !== "valid" ||
      !Number.isFinite(row.value) ||
      !Number.isFinite(t) ||
      !!row.zone !== !!active.zone ||
      (row.zone && !(row.zone.valid_fraction! >= 0.8))
    )
      continue;
    const day = new Date(t).toISOString().slice(0, 10);
    const h = Math.floor(t / hour);
    for (const key of [h - 1, h, h + 1])
      for (const s of hours.get(key) ?? []) {
        const distance = Math.abs(Date.parse(s.at) - t);
        if (
          distance > hour ||
          new Date(s.at).toISOString().slice(0, 10) !== day
        )
          continue;
        if (s.metric !== "soil" && (!s.issued || !(Date.parse(s.issued) <= t)))
          continue;
        const group = s.metric + ":" + s.source;
        if (!groups.has(group))
          groups.set(group, {
            source: s.source,
            metric: s.metric,
            days: new Map(),
          });
        const days = groups.get(group)!.days;
        const old = days.get(day);
        if (old) {
          const previous = Math.abs(
            Date.parse(old.at) - Date.parse(old.captured),
          );
          if (
            previous < distance ||
            (previous === distance &&
              (!s.issued ||
                !old.issued ||
                Date.parse(s.issued) <= Date.parse(old.issued)))
          )
            continue;
        }
        days.set(day, {
          day,
          x: row.value!,
          y: s.value,
          at: s.at,
          captured: row.acquired_at,
          issued: s.issued,
        });
      }
  }
  return [...groups.values()]
    .map(({ metric, source, days }) => {
      const pairs = [...days.values()].sort((a, b) =>
        b.day.localeCompare(a.day),
      );
      return { metric, source, pairs, r: pearson(pairs) };
    })
    .sort((a, b) => b.pairs.length - a.pairs.length);
}
