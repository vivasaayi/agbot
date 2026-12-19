// Keep the raw observation separate from Geo Hub's daily screening baseline.
export function pixelMessage(page, now = Date.now()) {
  let latest,
    time = -Infinity;
  for (const row of page.observations) {
    const timestamp = Date.parse(row.acquired_at);
    if (
      row.status !== "valid" ||
      !Number.isFinite(row.value) ||
      Math.abs(row.value) > 1 ||
      !Number.isFinite(timestamp) ||
      timestamp <= time ||
      timestamp > now
    )
      continue;
    time = timestamp;
    latest = row;
  }
  const partial = "Partial history. Open Atlas to check older dates.";
  if (!latest)
    return (
      "No usable NDVI at this point in the loaded dates." +
      (page.more ? " " + partial : "")
    );
  const day = new Date(time).toISOString().slice(0, 10);
  const source = latest.source_id || latest.source || "Unknown source";
  const reading = `Latest valid NDVI ${latest.value.toFixed(3)} · ${day} UTC · ${source}. `;
  if (page.more) return reading + partial;

  const signal = page.screening?.find(
    (s) =>
      latest.source_id &&
      latest.grid_id &&
      s.source_id === latest.source_id &&
      s.grid_id === latest.grid_id &&
      s.signal?.latest_day === day,
  )?.signal;
  if (signal?.status === "stale")
    return (
      reading + "Over 21 days old. Check for newer imagery before scouting."
    );
  if (signal?.status === "insufficient")
    return reading + "Too few comparable days to assess change.";
  if (
    !["decline", "increase", "stable"].includes(signal?.status) ||
    !Number.isFinite(signal.delta) ||
    !Number.isFinite(signal.threshold) ||
    !Number.isInteger(signal.days) ||
    signal.days < 4
  )
    return reading + "No comparable trend available.";

  const change = signal.delta.toFixed(3);
  const sign = signal.delta > 0 ? "+" : "";
  const evidence = `Daily NDVI vs. recent baseline ${sign}${change} · ${signal.days} observed days · threshold ±${signal.threshold.toFixed(3)}. `;
  if (signal.status === "decline")
    return (
      reading +
      evidence +
      "Greenness declined. Scout this spot to check the cause."
    );
  if (signal.status === "increase")
    return reading + evidence + "Greenness increased.";
  return reading + evidence + "Within the recent range.";
}

export function inspectPixels(panel, read) {
  let active;
  function clear() {
    active?.abort();
    active = undefined;
    panel.textContent = "";
  }
  async function select(point) {
    clear();
    const controller = new AbortController();
    active = controller;
    panel.textContent = "Checking local NDVI…";
    try {
      const page = await read(point, controller.signal);
      if (active === controller) panel.textContent = pixelMessage(page);
    } catch (error) {
      if (active !== controller) return;
      panel.textContent = [401, 403, 404].includes(error.status)
        ? "Cannot access this field’s local history."
        : error.offline
          ? "Reconnect to check local imagery."
          : "Could not load this point. Tap the map to try again.";
    }
  }
  return { clear, select };
}
