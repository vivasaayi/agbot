// UTC throughout, including seasons crossing a calendar year.
export function monthOffset(month, offset) {
  if (!/^[1-9]\d{3}-(0[1-9]|1[0-2])$/.test(month))
    throw new RangeError("Invalid season start");
  const date = new Date(month + "-01T00:00:00Z");
  date.setUTCMonth(date.getUTCMonth() + offset);
  return date.toISOString().slice(0, 7);
}

function mean(values) {
  return values.length
    ? values.reduce((a, b) => a + b, 0) / values.length
    : null;
}

// First average the harmonized observations within each observed day so a
// day with more sensor passes does not dominate the monthly estimate.
export function seasonRows(points, start, now = Date.now()) {
  const current = new Date(now).toISOString().slice(0, 7);
  const months = new Map();
  for (const point of points) {
    const timestamp = Date.parse(point.t);
    if (
      !Number.isFinite(timestamp) ||
      timestamp > now ||
      !Number.isFinite(point.value) ||
      Math.abs(point.value) > 1
    )
      continue;
    const date = new Date(timestamp).toISOString().slice(0, 10);
    const month = date.slice(0, 7);
    if (!months.has(month)) months.set(month, new Map());
    const days = months.get(month);
    if (!days.has(date)) days.set(date, []);
    days.get(date).push(point.value);
  }
  function daily(month) {
    return Array.from(months.get(month)?.values() || [], mean);
  }
  return Array.from({ length: 12 }, (_, index) => {
    const month = monthOffset(start, index);
    const days = daily(month);
    const prior = daily(monthOffset(month, -12));
    const status =
      month > current
        ? "upcoming"
        : month === current
          ? "partial"
          : days.length
            ? "observed"
            : "gap";
    return {
      month,
      status,
      days: days.length,
      mean: mean(days),
      priorDays: prior.length,
      previous: mean(prior),
    };
  });
}

export function reportSources(series) {
  const names = Object.keys(series.per_source).sort();
  const sources = names.map((name) => ({
    name,
    points: series.per_source[name],
  }));
  if (
    names.length > 1 &&
    series.harmonization.length === names.length - 1 &&
    series.harmonization.every((h) =>
      ["least_squares", "offset_only"].includes(h.method),
    )
  ) {
    sources.unshift({ name: "Aligned sources", points: series.merged });
  }
  if (!names.length) sources.push({ name: "No observations", points: [] });
  return sources;
}

function csvLabel(value) {
  const id = value.replace(/[\r\n\t]+/g, " ").replaceAll('"', '""');
  return '"' + (/^\s*[=+@-]/.test(id) ? "'" : "") + id + '"';
}

export function seasonCSV(fieldId, rows, source) {
  return (
    [
      "field_id,month_utc,status,observed_days,mean_ndvi,prior_days,prior_mean_ndvi,source",
      ...rows.map((row) =>
        [
          csvLabel(fieldId),
          row.month,
          row.status,
          row.days,
          row.mean?.toFixed(3),
          row.priorDays,
          row.previous?.toFixed(3),
          csvLabel(source),
        ].join(","),
      ),
    ].join("\r\n") + "\r\n"
  );
}

const guidance = new Map([
  [
    "decline",
    [
      "Vegetation signal decreased",
      "Scout the field. Check recent harvests, ground conditions and imagery quality before deciding on any treatment.",
    ],
  ],
  [
    "stable",
    [
      "Vegetation signal is steady",
      "Continue routine checks. A field average can hide local changes.",
    ],
  ],
  [
    "increase",
    [
      "Vegetation signal increased",
      "Compare growth with your crop stage and inspect any uneven areas on the map.",
    ],
  ],
  [
    "insufficient",
    [
      "More observations needed",
      "Keep recording field conditions while waiting for more usable imagery.",
    ],
  ],
  [
    "stale",
    [
      "Imagery is out of date",
      "Check satellite monitoring and confirm current conditions in the field.",
    ],
  ],
]);

export function screeningMessage(summary) {
  const score = summary?.screening;
  const message = guidance.get(score?.status);
  if (!message) {
    return {
      title: "Vegetation check unavailable",
      advice: "Refresh status to try again.",
    };
  }
  const values = [];
  const date = Date.parse(score.latest_day);
  if (Number.isFinite(date))
    values.push(new Date(date).toISOString().slice(0, 10) + " UTC");
  for (const [key, label] of [
    ["latest", "NDVI"],
    ["baseline", "baseline"],
    ["delta", "change"],
    ["threshold", "threshold"],
  ]) {
    if (Number.isFinite(score[key]))
      values.push(label + " " + score[key].toFixed(3));
  }
  return {
    title: message[0],
    advice: message[1],
    evidence: values.join(" · "),
    support: `Sampling support is ${score.confidence} across ${score.days} observed ${score.days === 1 ? "day" : "days"}. NDVI alone cannot identify a cause.`,
  };
}

export function fieldAlerts(feed, fieldId) {
  return feed.filter((alert) => alert.field_id === fieldId).slice(0, 3);
}
