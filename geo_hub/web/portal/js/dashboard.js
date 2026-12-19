import {
  monthOffset,
  seasonRows,
  reportSources,
  screeningMessage,
} from "./season.js";

export function reviewOrder(cards) {
  return [...cards].sort(
    (a, b) =>
      (b.recent_alerts_7d || 0) - (a.recent_alerts_7d || 0) ||
      (b.open_recommendations || 0) - (a.open_recommendations || 0) ||
      a.name.localeCompare(b.name),
  );
}

export function firstMonth(now) {
  return monthOffset(new Date(now).toISOString().slice(0, 7), -11);
}

// Keep unaligned sensor families separate. Prefer the family with the
// most observed days across the selected year when alignment is unavailable.
export function fieldYear(id, series, log, summary, now) {
  const start = firstMonth(now);
  const matches = (data) =>
    data?.field_id === id && data.metric === "sat.ndvi.mean";
  const sources = matches(series) ? reportSources(series) : [];
  const candidates = sources.map(({ name, points }) => {
    const rows = seasonRows(points, start, now);
    return { name, rows, days: rows.reduce((n, row) => n + row.days, 0) };
  });
  const basis =
    candidates[0]?.name === "Aligned sources"
      ? candidates[0]
      : candidates.sort((a, b) => b.days - a.days)[0];
  const known =
    Number.isSafeInteger(log?.total) &&
    Array.isArray(log.activities) &&
    log.total >= log.activities.length &&
    log.activities.every((a) => a.field_id === id);
  const partial = known && log.total > log.activities.length;
  const months = (basis?.rows ?? seasonRows([], start, now)).map((row) => {
    const events = known
      ? log.activities
          .filter((a) => a.occurred_at.slice(0, 7) === row.month)
          .map((a) => a.activity_type.replaceAll("_", " "))
      : null;
    return { ...row, events: partial && !events.length ? null : events };
  });
  return {
    source: basis?.name ?? null,
    months,
    partial,
    total: known ? log.total : null,
    signal:
      matches(summary) && summary.screening ? screeningMessage(summary) : null,
  };
}
