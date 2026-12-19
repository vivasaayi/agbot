import { useMemo } from "react";
import type { LayerKind, Observation } from "../../web/gis/observations";
import { observationLayers } from "../../web/gis/client.mjs";
import { compareSeasons } from "./season";

export function SeasonPanel({
  rows,
  kind,
  more,
}: {
  rows: Observation[];
  kind: LayerKind;
  more: boolean;
}) {
  const result = useMemo(() => compareSeasons(rows), [rows]);
  if (!result)
    return (
      <p>
        Year-over-year comparison needs valid readings with known sensor, grid
        and resolution.
      </p>
    );
  const { current, previous, source, resolution, grid, zone, delta } = result;
  const unit = observationLayers[kind].unit;
  const format = (v: number) => v.toFixed(3) + (unit === "1" ? "" : " " + unit);
  return (
    <div className="fusion">
      <strong>
        {kind.toUpperCase()} year over year
        {delta != null && " · " + (delta > 0 ? "+" : "") + format(delta)}
      </strong>
      <p>
        {source} · {resolution} m · 30 days through {current.end}
      </p>
      {delta === null ? (
        <p>
          Need two observed days in each window. Widen the date range to include{" "}
          {previous.start} through {current.end}.
        </p>
      ) : (
        <p>
          Check crop stage and planting dates before interpreting the
          difference. Scout the area if the change persists.
        </p>
      )}
      {more && (
        <p>
          Partial history. Load older observations to update this comparison.
        </p>
      )}
      <details>
        <summary>Comparison evidence</summary>
        <p>
          Five annual windows, newest first. Only loaded observations count.
        </p>
        {result.windows.map((w) => (
          <p key={w.end}>
            {w.start} to {w.end} · {w.days} {w.days === 1 ? "day" : "days"} ·{" "}
            {w.median === null ? "Insufficient data" : format(w.median)}
          </p>
        ))}
        <p>
          Median of daily {zone ? "zone means" : "pixel readings"} in UTC.
          Multiple readings on a day count once at their median.{" "}
          {zone && "Each observation covers at least 80% of the zone."}
        </p>
        <code>Grid {grid}</code>
      </details>
    </div>
  );
}
