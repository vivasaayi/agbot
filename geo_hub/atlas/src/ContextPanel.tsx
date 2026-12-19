import { useEffect, useMemo, useState } from "react";
import { request, type Observation } from "./history";
import { correlate, type Sample } from "./context";

type Data = { field_id: string; samples: Sample[]; truncated: boolean };
const labels = {
  soil: "Soil moisture (%)",
  rain: "Forecast precipitation (mm)",
  temperature: "Forecast air temperature (°C)",
};
export function ContextPanel({
  field,
  active,
  rows,
  more,
}: {
  field: string;
  active: Observation;
  rows: Observation[];
  more: boolean;
}) {
  const [open, show] = useState(false);
  const [result, set] = useState<Data | string>();
  const end = new Date(active.acquired_at).toISOString().slice(0, 10);
  const start = new Date(Date.parse(end) - 365 * 86400000)
    .toISOString()
    .slice(0, 10);
  useEffect(() => {
    if (!open) return;
    const ctrl = new AbortController();
    request<Data>(
      "/api/portal/fields/" +
        encodeURIComponent(field) +
        "/context?start=" +
        start +
        "&end=" +
        end,
      ctrl.signal,
    )
      .then((data) => {
        if (!ctrl.signal.aborted)
          set(data.field_id === field ? data : "Field mismatch.");
      })
      .catch(() => {
        if (!ctrl.signal.aborted)
          set("Could not load field context. Close and reopen to retry.");
      });
    return () => ctrl.abort();
  }, [field, start, end, open]);
  const matches = useMemo(
    () =>
      typeof result === "object" && !result.truncated
        ? correlate(rows, active, result.samples)
        : [],
    [rows, active, result],
  );
  return (
    <details
      className="fusion"
      onToggle={(e) => {
        show(e.currentTarget.open);
        if (!e.currentTarget.open) set(undefined);
      }}
    >
      <summary>Weather and soil correlations</summary>
      <p>
        {start} to {end} UTC · {active.source_id} · {active.gsd_m_per_px} m
      </p>
      <p>
        Nearest field reading within one hour on each imagery day. Forecasts are
        model estimates. Soil probes may be elsewhere in the field.
      </p>
      {more && (
        <p>
          Only loaded imagery contributes. Load older pages to extend the
          comparison.
        </p>
      )}
      {!result ? (
        <p role="status">Reading field context…</p>
      ) : typeof result === "string" ? (
        <p role="alert">{result}</p>
      ) : result.truncated ? (
        <p>Too many readings for a complete comparison.</p>
      ) : !matches.length ? (
        <p>No matching quality-checked field samples for this imagery.</p>
      ) : (
        <>
          <p>
            Pearson r needs five distinct paired days and variation in both
            series. Correlation alone cannot explain a crop change.
          </p>
          {matches.map(({ metric, source, r, pairs }) => (
            <details key={metric + source}>
              <summary>
                {labels[metric]} · {pairs.length} days ·{" "}
                {r === null ? "Insufficient evidence" : "r = " + r.toFixed(2)}
              </summary>
              <p>{source}</p>
              {pairs.map((p) => (
                <p key={p.day}>
                  Image {p.captured} · {p.x.toFixed(3)}
                  <br />
                  {p.at} · {p.y.toFixed(2)}
                  {p.issued && " · issued " + p.issued}
                </p>
              ))}
            </details>
          ))}
        </>
      )}
    </details>
  );
}
